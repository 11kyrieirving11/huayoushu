"""账号、邀请码与会话（阶段 3A）。

这一层只做"身份"，不碰任何账单逻辑。三条硬规矩：

1. 密码只存 PBKDF2-HMAC-SHA256 哈希（盐随机、迭代次数写在哈希串里），不存明文、
   也不存可逆加密；验证用 `hmac.compare_digest` 做等时比较。
2. 邀请码同样不落明文：数据库里只存 HMAC-SHA256（密钥是本机随机生成的 install secret，
   存在 app_settings 里）。创建时把明文返回一次，之后谁也查不出来。
3. 日志里不出现密码、邀请码明文、会话令牌；失败原因只记"哪一类"。

注意：这不是一个面向公网的多租户系统。它只保证同一台机器上的几个试用者互相看不到
对方的数据；真正的公网加固（HTTPS、CSRF、审计）不在本阶段范围内。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from .. import db

SESSION_COOKIE = "hys_session"
SESSION_TTL_HOURS = 72
PASSWORD_ITERATIONS = 210_000
MAX_FAILURES = 5
FAILURE_WINDOW_MINUTES = 15
LOCK_MINUTES = 15
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 去掉容易看错的 I/O/0/1
MIN_PASSWORD_LENGTH = 8
SECRET_KEY = "auth_secret"


class AuthError(ValueError):
    """账号相关的可预期错误（会被路由转成 4xx）。"""

    code = "auth_error"
    status = 400

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None):
        super().__init__(message)
        if code:
            self.code = code
        if status:
            self.status = status


class InvalidCredentials(AuthError):
    code = "invalid_credentials"
    status = 401


class RateLimited(AuthError):
    code = "rate_limited"
    status = 429


class InviteError(AuthError):
    code = "invite_invalid"
    status = 400


def _now() -> datetime:
    return datetime.now()


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


# ---------------------------------------------------------------- 密码


def hash_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(f"密码至少 {MIN_PASSWORD_LENGTH} 位")
    if len(password) > 200:
        raise AuthError("密码太长了，最多 200 位")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------- 邀请码


def _install_secret(conn: sqlite3.Connection) -> bytes:
    """本机专用的邀请码哈希密钥。第一次用到时随机生成并存进 app_settings。"""
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (SECRET_KEY,)).fetchone()
    if row and row[0]:
        return bytes.fromhex(row[0])
    secret = secrets.token_bytes(32)
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
        (SECRET_KEY, secret.hex()),
    )
    return secret


def normalize_invite_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def invite_hash(conn: sqlite3.Connection, code: str) -> str:
    secret = _install_secret(conn)
    normalized = normalize_invite_code(code)
    return hmac.new(secret, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def _generate_code() -> str:
    groups = [
        "".join(secrets.choice(INVITE_ALPHABET) for _ in range(4)),
        "".join(secrets.choice(INVITE_ALPHABET) for _ in range(4)),
        "".join(secrets.choice(INVITE_ALPHABET) for _ in range(4)),
    ]
    return "HYS-" + "-".join(groups)


def code_hint(code: str) -> str:
    normalized = normalize_invite_code(code)
    return f"****-{normalized[-4:]}"


def create_invite(
    conn: sqlite3.Connection,
    *,
    created_by: int | None,
    max_uses: int = 1,
    valid_days: int | None = 7,
    note: str = "",
) -> dict[str, Any]:
    if not (1 <= int(max_uses) <= 500):
        raise InviteError("使用次数要在 1 到 500 之间")
    code = _generate_code()
    now = _now()
    expires_at = _iso(now + timedelta(days=int(valid_days))) if valid_days else None
    cursor = conn.execute(
        "INSERT INTO invites (code_hash, code_hint, created_by, created_at, expires_at,"
        " max_uses, used_count, note) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
        (invite_hash(conn, code), code_hint(code), created_by, _iso(now), expires_at, int(max_uses), note[:120]),
    )
    return {
        "id": int(cursor.lastrowid),
        "code": code,  # 只在这里返回一次
        "code_hint": code_hint(code),
        "max_uses": int(max_uses),
        "used_count": 0,
        "expires_at": expires_at,
        "note": note[:120],
    }


def find_invite(conn: sqlite3.Connection, code: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM invites WHERE code_hash = ?", (invite_hash(conn, code),)
    ).fetchone()
    return dict(row) if row else None


def invite_usable(invite: dict[str, Any], now: datetime | None = None) -> tuple[bool, str]:
    """返回 (能不能用, 中文原因)。原因只给"哪一类"，不回显邀请码本身。"""
    moment = now or _now()
    if invite.get("revoked_at"):
        return False, "这个邀请码已经被撤销"
    expires_at = invite.get("expires_at")
    if expires_at:
        try:
            if datetime.fromisoformat(str(expires_at)) < moment:
                return False, "这个邀请码已经过期"
        except ValueError:
            return False, "这个邀请码的有效期记录有问题，请联系管理员重新生成"
    if int(invite.get("used_count") or 0) >= int(invite.get("max_uses") or 1):
        return False, "这个邀请码的使用次数已经用完了"
    return True, ""


def list_invites(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM invites ORDER BY id DESC").fetchall()
    now = _now()
    result = []
    for row in rows:
        item = dict(row)
        usable, reason = invite_usable(item, now)
        item["usable"] = usable
        item["unusable_reason"] = reason
        item.pop("code_hash", None)
        result.append(item)
    return result


def revoke_invite(conn: sqlite3.Connection, invite_id: int) -> bool:
    cursor = conn.execute(
        "UPDATE invites SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
        (_iso(_now()), invite_id),
    )
    return cursor.rowcount > 0


# ---------------------------------------------------------------- 账号


def get_user(conn: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def get_user_by_name(conn: sqlite3.Connection, username: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username,)).fetchone()
    return dict(row) if row else None


def public_user(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    return {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "created_at": user.get("created_at"),
        "last_login_at": user.get("last_login_at"),
    }


def create_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    role: str = "user",
) -> dict[str, Any]:
    name = (username or "").strip()
    if not (2 <= len(name) <= 32):
        raise AuthError("用户名要 2 到 32 个字符")
    if not all(ch.isalnum() or ch in "_-" for ch in name):
        raise AuthError("用户名只能用字母、数字、下划线和短横线")
    if get_user_by_name(conn, name):
        raise AuthError("这个用户名已经被占用了，换一个")
    if role not in ("user", "admin"):
        raise AuthError("角色只能是 user 或 admin")
    now = _iso(_now())
    cursor = conn.execute(
        "INSERT INTO users (username, password_hash, role, is_active, created_at)"
        " VALUES (?, ?, ?, 1, ?)",
        (name, hash_password(password), role, now),
    )
    return get_user(conn, int(cursor.lastrowid))  # type: ignore[return-value]


def register_with_invite(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    invite_code: str,
) -> dict[str, Any]:
    """邀请制注册：没有可用邀请码就绝不建账号。"""
    if not (invite_code or "").strip():
        raise InviteError("请填写邀请码")
    invite = find_invite(conn, invite_code)
    if invite is None:
        raise InviteError("邀请码不对，或者已经被撤销了")
    usable, reason = invite_usable(invite)
    if not usable:
        raise InviteError(reason)
    user = create_user(conn, username=username, password=password)
    cursor = conn.execute(
        "UPDATE invites SET used_count = used_count + 1"
        " WHERE id = ? AND used_count < max_uses AND revoked_at IS NULL",
        (invite["id"],),
    )
    if cursor.rowcount != 1:
        raise InviteError("这个邀请码刚刚被用完了，请联系管理员再要一个")
    return user


def _client_key(ip: str) -> str:
    return hashlib.sha256((ip or "").encode("utf-8")).hexdigest()[:16]


def recent_failures(conn: sqlite3.Connection, username: str, ip: str) -> int:
    since = _iso(_now() - timedelta(minutes=FAILURE_WINDOW_MINUTES))
    row = conn.execute(
        "SELECT COUNT(*) FROM login_attempts"
        " WHERE username_key = ? AND client_key = ? AND ok = 0 AND attempted_at >= ?",
        (username.strip().lower(), _client_key(ip), since),
    ).fetchone()
    return int(row[0] or 0)


def _record_attempt(conn: sqlite3.Connection, username: str, ip: str, ok: bool) -> None:
    conn.execute(
        "INSERT INTO login_attempts (username_key, client_key, attempted_at, ok) VALUES (?, ?, ?, ?)",
        (username.strip().lower(), _client_key(ip), _iso(_now()), 1 if ok else 0),
    )


def authenticate(
    conn: sqlite3.Connection, *, username: str, password: str, ip: str = ""
) -> dict[str, Any]:
    failures = recent_failures(conn, username, ip)
    if failures >= MAX_FAILURES:
        raise RateLimited(
            f"这个用户名失败太多次了，请等 {LOCK_MINUTES} 分钟再试。"
        )
    user = get_user_by_name(conn, (username or "").strip())
    if user is None or not verify_password(password or "", user["password_hash"]):
        _record_attempt(conn, username, ip, False)
        # 关键：调用方拿到异常后往往会 rollback，那样这次失败就白记了，
        # 限速也就形同虚设。所以这里立刻提交一次（只影响 login_attempts 这一行）。
        conn.commit()
        raise InvalidCredentials("用户名或密码不对")
    if not int(user.get("is_active", 1)):
        _record_attempt(conn, username, ip, False)
        conn.commit()
        raise InvalidCredentials("这个账号已经停用了")
    _record_attempt(conn, username, ip, True)
    conn.commit()
    conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_iso(_now()), user["id"]))
    return user


# ---------------------------------------------------------------- 会话


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(conn: sqlite3.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = _now()
    conn.execute(
        "INSERT INTO user_sessions (user_id, token_hash, created_at, expires_at, last_seen_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (
            user_id,
            _token_hash(token),
            _iso(now),
            _iso(now + timedelta(hours=SESSION_TTL_HOURS)),
            _iso(now),
        ),
    )
    return token


def session_user(conn: sqlite3.Connection, token: str | None) -> dict[str, Any] | None:
    """按 Cookie 里的令牌找回用户；过期/被撤销/已停用都当成未登录。"""
    if not token:
        return None
    row = conn.execute(
        "SELECT * FROM user_sessions WHERE token_hash = ?", (_token_hash(token),)
    ).fetchone()
    if row is None:
        return None
    session = dict(row)
    try:
        if datetime.fromisoformat(str(session["expires_at"])) < _now():
            conn.execute("DELETE FROM user_sessions WHERE id = ?", (session["id"],))
            return None
    except ValueError:
        return None
    user = get_user(conn, session["user_id"])
    if user is None or not int(user.get("is_active", 1)):
        return None
    conn.execute(
        "UPDATE user_sessions SET last_seen_at = ? WHERE id = ?",
        (_iso(_now()), session["id"]),
    )
    return user


def revoke_session(conn: sqlite3.Connection, token: str | None) -> None:
    if not token:
        return
    conn.execute("DELETE FROM user_sessions WHERE token_hash = ?", (_token_hash(token),))


def purge_expired_sessions(conn: sqlite3.Connection) -> int:
    cursor = conn.execute("DELETE FROM user_sessions WHERE expires_at < ?", (_iso(_now()),))
    return cursor.rowcount


# ---------------------------------------------------------------- 删除账号


def delete_user(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    """删账号并清空它名下的全部业务数据。不碰别人的数据、不碰全局分类。

    顺序上先删"子表"，再删计划与账号；user_id 上有 ON DELETE CASCADE，
    但这里仍显式删一遍，旧库（迁移加列、没有真正外键约束）也能删干净。
    """
    counts: dict[str, int] = {}
    plan_ids = [row[0] for row in conn.execute("SELECT id FROM plans WHERE user_id = ?", (user_id,))]
    if plan_ids:
        placeholders = ",".join("?" * len(plan_ids))
        for table in ("necessary_items", "category_budgets", "transaction_flags"):
            cursor = conn.execute(f"DELETE FROM {table} WHERE plan_id IN ({placeholders})", plan_ids)
            counts[table] = cursor.rowcount
    for table in ("purchases", "transactions", "import_batches", "ai_call_log", "category_memory"):
        cursor = conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        counts[table] = cursor.rowcount
    cursor = conn.execute("DELETE FROM transaction_flags WHERE tx_id NOT IN (SELECT id FROM transactions)")
    counts["orphan_flags"] = cursor.rowcount
    cursor = conn.execute("DELETE FROM plans WHERE user_id = ?", (user_id,))
    counts["plans"] = cursor.rowcount
    conn.execute("DELETE FROM user_settings WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    counts["users"] = 1
    # 截图原图放在用户自己的临时目录里，删号必须一起清掉 —— 那里面是支付截图
    try:
        from . import image_import  # 局部导入，避免模块级循环依赖

        counts["screenshot_files"] = image_import.delete_user_files(user_id)
    except Exception:  # pragma: no cover - 清理失败不该让删号整体失败
        counts["screenshot_files"] = 0
    return counts

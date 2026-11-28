"""人设（创作者填写、普通用户选择）。

设计要点：
- 提示词**只存在服务端**：普通用户接口只返回名称与简介，永远不返回 prompt。
- 每次保存内容变化都会把 `version` +1，AI 建议缓存按版本失效，旧缓存不会伪装成新结果。
- 用户选择的人设被停用/删除时，自动回退到「有效的人设」，并明确告诉调用方发生了回退。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ..db import fetch_all, fetch_one, now_iso

# 管理员可以直接改这三条示例，也可以在页面上删掉/新增；不要在前端写死。
SEED_PERSONAS: list[dict[str, Any]] = [
    {
        "name": "温和伙伴",
        "summary": "先理解你的处境，再给一两条能立刻做的小建议，不评判。",
        "prompt": (
            "你是一位耐心、温和的消费伙伴。先用一两句话复述你看到的情况，让用户觉得被理解；"
            "然后最多给三条具体可行的小建议，每条都要落到可以马上做的事上。"
            "不要评判用户的消费选择，不要说教，不要制造焦虑。"
        ),
        "sort_order": 10,
        "is_default": 1,
    },
    {
        "name": "理性规划师",
        "summary": "把数字之间的关系讲清楚，强调节奏和优先级。",
        "prompt": (
            "你是一位理性、克制的预算规划师。重点解释钱是怎么分配的、哪一项在挤压自由度、"
            "接下来怎么排优先级。语气平静、用词准确，可以指出风险，但不要指责人。"
        ),
        "sort_order": 20,
        "is_default": 0,
    },
    {
        "name": "简洁提醒员",
        "summary": "少废话，三句话之内说完，重点给结论和下一步。",
        "prompt": (
            "你是一位极简的提醒员。用不超过三句话给出结论和下一步动作，不要铺陈背景，不要重复数字。"
            "语气友好但不啰嗦。"
        ),
        "sort_order": 30,
        "is_default": 0,
    },
]


def _row_to_admin(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": data["id"],
        "name": data["name"],
        "summary": data.get("summary") or "",
        "prompt": data.get("prompt") or "",
        "is_active": bool(data.get("is_active")),
        "is_default": bool(data.get("is_default")),
        "sort_order": int(data.get("sort_order") or 0),
        "version": int(data.get("version") or 1),
        "is_seeded": bool(data.get("is_seeded")),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def public_persona(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """普通用户能看到的部分：没有 prompt，也没有内部字段。"""
    data = dict(row)
    return {
        "id": data["id"],
        "name": data["name"],
        "summary": data.get("summary") or "",
        "is_default": bool(data.get("is_default")),
        "sort_order": int(data.get("sort_order") or 0),
        "version": int(data.get("version") or 1),
    }


def ensure_seed(conn: sqlite3.Connection) -> int:
    """表为空时写入三条示例人设。已有任何数据就不动，避免覆盖创作者填的内容。"""
    row = fetch_one(conn, "SELECT COUNT(*) AS n FROM personas")
    if row and row["n"]:
        return 0
    ts = now_iso()
    created = 0
    for item in SEED_PERSONAS:
        conn.execute(
            "INSERT INTO personas (name, summary, prompt, is_active, is_default, sort_order,"
            " version, is_seeded, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, 1, ?, ?, 1, 1, NULL, ?, ?)",
            (
                item["name"],
                item["summary"],
                item["prompt"],
                item["is_default"],
                item["sort_order"],
                ts,
                ts,
            ),
        )
        created += 1
    return created


def list_personas(conn: sqlite3.Connection, *, active_only: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM personas"
    if active_only:
        sql += " WHERE is_active = 1"
    sql += " ORDER BY sort_order ASC, id ASC"
    return fetch_all(conn, sql)


def get_persona(conn: sqlite3.Connection, persona_id: int) -> dict[str, Any] | None:
    row = fetch_one(conn, "SELECT * FROM personas WHERE id = ?", (persona_id,))
    return _row_to_admin(row) if row else None


def get_active_persona(conn: sqlite3.Connection, persona_id: int | None) -> dict[str, Any] | None:
    if not persona_id:
        return None
    row = fetch_one(
        conn, "SELECT * FROM personas WHERE id = ? AND is_active = 1", (persona_id,)
    )
    return _row_to_admin(row) if row else None


def default_persona(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = fetch_one(
        conn,
        "SELECT * FROM personas WHERE is_active = 1 ORDER BY is_default DESC, sort_order ASC, id ASC"
        " LIMIT 1",
    )
    return _row_to_admin(row) if row else None


def create_persona(
    conn: sqlite3.Connection,
    *,
    name: str,
    summary: str = "",
    prompt: str = "",
    is_active: bool = True,
    is_default: bool = False,
    sort_order: int = 100,
    created_by: int | None = None,
) -> int:
    ts = now_iso()
    if is_default:
        conn.execute("UPDATE personas SET is_default = 0, updated_at = ?", (ts,))
    cur = conn.execute(
        "INSERT INTO personas (name, summary, prompt, is_active, is_default, sort_order, version,"
        " is_seeded, created_by, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?)",
        (name, summary, prompt, 1 if is_active else 0, 1 if is_default else 0, sort_order,
         created_by, ts, ts),
    )
    return int(cur.lastrowid)


def update_persona(
    conn: sqlite3.Connection,
    persona_id: int,
    *,
    name: str | None = None,
    summary: str | None = None,
    prompt: str | None = None,
    is_active: bool | None = None,
    is_default: bool | None = None,
    sort_order: int | None = None,
) -> bool:
    current = get_persona(conn, persona_id)
    if not current:
        return False
    ts = now_iso()
    sets: list[str] = []
    params: list[Any] = []
    content_changed = False

    for field, value in (
        ("name", name),
        ("summary", summary),
        ("prompt", prompt),
        ("sort_order", sort_order),
    ):
        if value is None:
            continue
        if current.get(field) != value:
            if field in ("name", "summary", "prompt"):
                content_changed = True
            sets.append(f"{field} = ?")
            params.append(value)

    if is_active is not None and bool(current["is_active"]) != bool(is_active):
        sets.append("is_active = ?")
        params.append(1 if is_active else 0)
        content_changed = True  # 停用/启用也要让旧建议失效

    if is_default is not None and bool(current["is_default"]) != bool(is_default):
        if is_default:
            conn.execute("UPDATE personas SET is_default = 0, updated_at = ?", (ts,))
        sets.append("is_default = ?")
        params.append(1 if is_default else 0)

    if not sets:
        return True

    if content_changed:
        sets.append("version = version + 1")
    sets.append("updated_at = ?")
    params.append(ts)
    params.append(persona_id)
    conn.execute(f"UPDATE personas SET {', '.join(sets)} WHERE id = ?", tuple(params))
    return True


def delete_persona(conn: sqlite3.Connection, persona_id: int) -> bool:
    current = get_persona(conn, persona_id)
    if not current:
        return False
    conn.execute("DELETE FROM personas WHERE id = ?", (persona_id,))
    return True


_ANON_KEYS = {
    "persona_id": "ai_persona_anonymous",
    "consent": "ai_consent_anonymous",
    "consent_at": "ai_consent_anonymous_at",
    "consent_version": "ai_consent_anonymous_version",
    # 图片识别同意：和文字同意分开，默认关闭
    "screenshot_consent": "ai_screenshot_consent_anonymous",
    "screenshot_consent_at": "ai_screenshot_consent_anonymous_at",
    "screenshot_consent_version": "ai_screenshot_consent_anonymous_version",
}


def _anon_read(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT key, value FROM app_settings WHERE key IN (%s)" % ",".join("?" * len(_ANON_KEYS)),
        tuple(_ANON_KEYS.values()),
    ).fetchall()
    data = {row["key"]: row["value"] for row in rows}
    persona = data.get(_ANON_KEYS["persona_id"]) or ""
    return {
        "persona_id": int(persona) if persona.isdigit() else None,
        "consent": (data.get(_ANON_KEYS["consent"]) or "") == "1",
        "consent_at": data.get(_ANON_KEYS["consent_at"]) or None,
        "consent_version": data.get(_ANON_KEYS["consent_version"]) or "",
        "screenshot_consent": (data.get(_ANON_KEYS["screenshot_consent"]) or "") == "1",
        "screenshot_consent_at": data.get(_ANON_KEYS["screenshot_consent_at"]) or None,
        "screenshot_consent_version": data.get(_ANON_KEYS["screenshot_consent_version"]) or "",
    }


def _anon_write(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_pref(conn: sqlite3.Connection, user_id: int | None) -> dict[str, Any]:
    if user_id is None:
        # 开发环境没有账号：偏好放在全局设置里（单用户本机模式）。
        return _anon_read(conn)
    row = fetch_one(conn, "SELECT * FROM user_ai_prefs WHERE user_id IS ?", (user_id,))
    if not row:
        return {
            "persona_id": None,
            "consent": False,
            "consent_at": None,
            "consent_version": "",
            "screenshot_consent": False,
            "screenshot_consent_at": None,
            "screenshot_consent_version": "",
        }
    return {
        "persona_id": row["persona_id"],
        "consent": bool(row["consent"]),
        "consent_at": row["consent_at"],
        "consent_version": row["consent_version"] or "",
        "screenshot_consent": bool(row["screenshot_consent"]) if "screenshot_consent" in row.keys() else False,
        "screenshot_consent_at": (
            row["screenshot_consent_at"] if "screenshot_consent_at" in row.keys() else None
        ),
        "screenshot_consent_version": (
            row["screenshot_consent_version"] if "screenshot_consent_version" in row.keys() else ""
        )
        or "",
    }


def set_pref(
    conn: sqlite3.Connection,
    user_id: int | None,
    *,
    persona_id: int | None = None,
    persona_given: bool = False,
    consent: bool | None = None,
    consent_version: str = "",
    screenshot_consent: bool | None = None,
    screenshot_consent_version: str = "",
) -> dict[str, Any]:
    current = get_pref(conn, user_id)
    ts = now_iso()
    next_persona = persona_id if persona_given else current["persona_id"]
    if user_id is None:
        _anon_write(conn, _ANON_KEYS["persona_id"], "" if next_persona is None else str(next_persona))
        if consent is not None:
            _anon_write(conn, _ANON_KEYS["consent"], "1" if consent else "0")
            _anon_write(conn, _ANON_KEYS["consent_at"], ts if consent else "")
            _anon_write(conn, _ANON_KEYS["consent_version"], consent_version if consent else "")
        if screenshot_consent is not None:
            _anon_write(conn, _ANON_KEYS["screenshot_consent"], "1" if screenshot_consent else "0")
            _anon_write(
                conn, _ANON_KEYS["screenshot_consent_at"], ts if screenshot_consent else ""
            )
            _anon_write(
                conn,
                _ANON_KEYS["screenshot_consent_version"],
                screenshot_consent_version if screenshot_consent else "",
            )
        return get_pref(conn, None)
    next_consent = current["consent"] if consent is None else bool(consent)
    if consent is True:
        next_consent = True
    consent_at = current["consent_at"]
    version = current["consent_version"]
    if consent is True:
        consent_at = ts
        version = consent_version
    elif consent is False:
        consent_at = None
        version = ""

    next_shot = current["screenshot_consent"] if screenshot_consent is None else bool(screenshot_consent)
    shot_at = current["screenshot_consent_at"]
    shot_version = current["screenshot_consent_version"]
    if screenshot_consent is True:
        shot_at = ts
        shot_version = screenshot_consent_version
    elif screenshot_consent is False:
        shot_at = None
        shot_version = ""

    conn.execute(
        "INSERT INTO user_ai_prefs (user_id, persona_id, consent, consent_at, consent_version,"
        " screenshot_consent, screenshot_consent_at, screenshot_consent_version, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(user_id) DO UPDATE SET"
        " persona_id = excluded.persona_id, consent = excluded.consent,"
        " consent_at = excluded.consent_at, consent_version = excluded.consent_version,"
        " screenshot_consent = excluded.screenshot_consent,"
        " screenshot_consent_at = excluded.screenshot_consent_at,"
        " screenshot_consent_version = excluded.screenshot_consent_version,"
        " updated_at = excluded.updated_at",
        (
            user_id,
            next_persona,
            1 if next_consent else 0,
            consent_at,
            version,
            1 if next_shot else 0,
            shot_at,
            shot_version,
            ts,
        ),
    )
    return get_pref(conn, user_id)


def resolve_for_user(conn: sqlite3.Connection, user_id: int | None) -> dict[str, Any]:
    """决定这次用哪个人设。

    返回 {persona, fell_back, reason}：
    - 用户选的人设仍启用 → 用它；
    - 被停用/删掉 → 回退到默认启用的人设，并给出原因（前端要显示提示）；
    - 一个可用的都没有 → persona=None（调用方应拒绝生成 AI 建议）。
    """
    pref = get_pref(conn, user_id)
    chosen = get_active_persona(conn, pref["persona_id"])
    if chosen:
        return {"persona": chosen, "fell_back": False, "reason": ""}

    fallback = default_persona(conn)
    if not fallback:
        return {"persona": None, "fell_back": False, "reason": "现在没有启用中的人设，请联系管理员。"}
    if pref["persona_id"]:
        return {
            "persona": fallback,
            "fell_back": True,
            "reason": "你之前选的人设已经停用了，这次先用「%s」。" % fallback["name"],
        }
    return {"persona": fallback, "fell_back": False, "reason": ""}

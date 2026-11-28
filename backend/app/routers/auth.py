"""账号接口：邀请制注册、登录、退出、删除账号、管理员管理邀请码。

安全要点（写在这里，方便后面的人看懂为什么这么写）：

* 注册必须带有效邀请码，项目里没有"公开注册"这个开关。
* 会话令牌放在 **HttpOnly Cookie** 里，前端拿不到，也不写 localStorage。
* 登录失败有次数限制（同一用户名 + 来源 15 分钟内 5 次）；失败原因只说"用户名或密码不对"，
  不区分"用户不存在"和"密码错"，避免被用来枚举账号。
* 管理员只能管邀请码和账号，**不能读别人的账单**：这里没有任何"看某个用户的账单"的接口。
* 日志里不打印密码、邀请码明文与令牌。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from .. import config, db
from ..schemas import AccountDeleteIn, InviteCreateIn, LoginIn, RegisterIn
from ..services import auth
from ..services.scope import Scope, get_scope, login_required, optional_scope

logger = logging.getLogger("huayoushu.auth")

router = APIRouter(prefix="/api")

SESSION_MAX_AGE = auth.SESSION_TTL_HOURS * 3600


def _client_ip(request: Request) -> str:
    return (request.client.host if request.client else "") or ""


def _set_session_cookie(response: Response, token: str) -> None:
    # 阶段 3C：走 Tailscale Serve 时浏览器看到的是 https，给 Cookie 加 Secure；
    # 直接监听 Tailscale 地址（bind 模式）是明文 http，加 Secure 反而登不上，所以按模式区分。
    secure = (
        config.ENV == "trial"
        and config.REMOTE_MODE == "tailscale"
        and config.TAILSCALE_MODE == "serve"
    )
    response.set_cookie(
        key=auth.SESSION_COOKIE,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(auth.SESSION_COOKIE, path="/")


def _auth_error(exc: auth.AuthError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


@router.get("/auth/me")
def whoami(scope: Scope = Depends(optional_scope)):
    """前端启动时问一句"我是谁"。未登录时 authenticated=false，不报错。"""
    return {
        "ok": True,
        "authenticated": scope.user_id is not None,
        "user": auth.public_user(scope.user),
        "env": config.ENV,
        "env_label": config.ENV_LABELS.get(config.ENV, ""),
        "login_required": login_required(),
        "registration": {"open": False, "invite_required": True},
        "is_admin": scope.is_admin,
    }


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register(payload: RegisterIn, request: Request, response: Response):
    try:
        with db.connect() as conn:
            user = auth.register_with_invite(
                conn,
                username=payload.username,
                password=payload.password,
                invite_code=payload.invite_code,
            )
            # 注册失败时事务会整体回滚，邀请码的使用次数不会被白扣
            token = auth.create_session(conn, user["id"])
    except auth.AuthError as exc:
        raise _auth_error(exc) from exc
    _set_session_cookie(response, token)
    logger.info("新用户注册成功（id=%s）", user["id"])
    return {"ok": True, "user": auth.public_user(user), "message": "注册成功，已经帮你登录"}


@router.post("/auth/login")
def login(payload: LoginIn, request: Request, response: Response):
    try:
        with db.connect() as conn:
            user = auth.authenticate(
                conn,
                username=payload.username,
                password=payload.password,
                ip=_client_ip(request),
            )
            auth.purge_expired_sessions(conn)
            token = auth.create_session(conn, user["id"])
    except auth.AuthError as exc:
        raise _auth_error(exc) from exc
    _set_session_cookie(response, token)
    logger.info("登录成功（id=%s）", user["id"])
    return {"ok": True, "user": auth.public_user(user), "message": "登录成功"}


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(auth.SESSION_COOKIE)
    with db.connect() as conn:
        auth.revoke_session(conn, token)
    _clear_session_cookie(response)
    return {"ok": True, "message": "已经退出登录"}


@router.post("/account/delete")
def delete_account(payload: AccountDeleteIn, response: Response, scope: Scope = Depends(get_scope)):
    """删账号：清空本人账单、预算、购买、导入批次与设置，别人的数据一点不动。"""
    scope.require_login()
    with db.connect() as conn:
        user = auth.get_user(conn, scope.user_id)  # type: ignore[arg-type]
        if user is None:
            raise HTTPException(status_code=404, detail="账号不存在")
        if not auth.verify_password(payload.password, user["password_hash"]):
            raise HTTPException(status_code=400, detail="密码不对，账号没有删除")
        counts = auth.delete_user(conn, scope.user_id)  # type: ignore[arg-type]
    _clear_session_cookie(response)
    logger.info("账号已删除（id=%s，清理 %s 条记录）", scope.user_id, sum(counts.values()))
    return {
        "ok": True,
        "message": "账号和你的账单都已经删除，这个操作不可撤销。",
        "deleted": counts,
    }


# ---------------------------------------------------------------- 管理员


@router.get("/admin/invites")
def admin_list_invites(scope: Scope = Depends(get_scope)):
    scope.require_admin()
    with db.connect() as conn:
        return {"ok": True, "invites": auth.list_invites(conn)}


@router.post("/admin/invites", status_code=status.HTTP_201_CREATED)
def admin_create_invite(payload: InviteCreateIn, scope: Scope = Depends(get_scope)):
    scope.require_admin()
    try:
        with db.connect() as conn:
            invite = auth.create_invite(
                conn,
                created_by=scope.user_id,
                max_uses=payload.max_uses,
                valid_days=payload.valid_days,
                note=payload.note,
            )
    except auth.AuthError as exc:
        raise _auth_error(exc) from exc
    logger.info("创建邀请码（id=%s，可用 %s 次）", invite["id"], invite["max_uses"])
    return {
        "ok": True,
        "invite": invite,
        "message": "邀请码只显示这一次，请现在复制发给同学。",
    }


@router.post("/admin/invites/{invite_id}/revoke")
def admin_revoke_invite(invite_id: int, scope: Scope = Depends(get_scope)):
    scope.require_admin()
    with db.connect() as conn:
        changed = auth.revoke_invite(conn, invite_id)
    if not changed:
        raise HTTPException(status_code=404, detail="邀请码不存在，或者已经撤销过了")
    logger.info("撤销邀请码（id=%s）", invite_id)
    return {"ok": True, "message": "邀请码已撤销，之后用它注册会被拒绝"}


@router.get("/admin/users")
def admin_list_users(scope: Scope = Depends(get_scope)):
    """只列账号本身。**不返回任何账单、金额、预算信息**——管理员不是数据的主人。"""
    scope.require_admin()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, username, role, is_active, created_at, last_login_at"
            " FROM users ORDER BY id"
        ).fetchall()
    return {"ok": True, "users": [dict(row) for row in rows]}

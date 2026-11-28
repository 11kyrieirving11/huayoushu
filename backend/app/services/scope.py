"""请求作用域：每个请求都先确认"这是谁"，再决定能看见哪些数据。

规则很简单，但必须写死在这里，不能由前端传：

* `development`：本机开发者环境，允许匿名（user_id = None），保持原来的单人流程。
* `trial` / `test` 等其它环境：**必须登录**。没有会话直接 401，前端跳登录页。
* 任何环境下，客户端传 `user_id`、`X-User-Id` 之类的参数都**一律忽略**：
  身份只来自服务端会话（HttpOnly Cookie）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status

from .. import config, db
from . import auth


@dataclass(frozen=True)
class Scope:
    """当前请求的身份作用域。"""

    user_id: int | None
    user: dict[str, Any] | None
    env: str

    @property
    def is_anonymous(self) -> bool:
        return self.user_id is None

    @property
    def is_admin(self) -> bool:
        return bool(self.user and self.user.get("role") == "admin")

    def require_login(self) -> "Scope":
        if self.user_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="请先登录",
                headers={"WWW-Authenticate": "Cookie"},
            )
        return self

    def require_admin(self) -> "Scope":
        self.require_login()
        if not self.is_admin:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="只有管理员能做这件事")
        return self

    def require_self(self, user_id: int | None) -> None:
        """确认目标记录属于当前用户。不属于就当作"不存在"，不泄露记录是否存在。"""
        if self.user_id is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="这笔记录不存在，可能已经被删除")
        if user_id is not None and int(user_id) != int(self.user_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="这笔记录不存在，可能已经被删除")


def login_required(env: str | None = None) -> bool:
    """哪些环境必须登录。测试环境跟试用环境一样严格，方便测。"""
    current = env or config.ENV
    return current != "development"


def get_scope(request: Request) -> Scope:
    """FastAPI 依赖：解析会话，返回当前身份作用域。"""
    token = request.cookies.get(auth.SESSION_COOKIE)
    with db.connect() as conn:
        user = auth.session_user(conn, token)
    env = config.ENV
    if user is None and login_required(env):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="请先登录",
            headers={"WWW-Authenticate": "Cookie"},
        )
    return Scope(user_id=(user["id"] if user else None), user=user, env=env)


def optional_scope(request: Request) -> Scope:
    """跟 get_scope 一样，但 trial 下未登录不报错（给 /api/auth/me 这类接口用）。"""
    token = request.cookies.get(auth.SESSION_COOKIE)
    with db.connect() as conn:
        user = auth.session_user(conn, token)
    return Scope(user_id=(user["id"] if user else None), user=user, env=config.ENV)


def scope_user_id(scope: Scope) -> int | None:
    """业务层要的只是 user_id；dev 匿名时是 None（查询用 IS ? 处理）。"""
    return scope.user_id

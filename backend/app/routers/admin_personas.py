"""管理员的人设管理接口。

只有管理员能进：创建、编辑、停用、设默认、删除、调顺序。
普通用户只能看到启用中的人设的名称与简介（见 `/api/ai/personas`）。
人设提示词只存在服务端，本文件的响应也只在**管理员**请求里返回 prompt。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..db import connect, fetch_one
from ..schemas import PersonaIn, PersonaPatch
from ..services import personas
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api/admin/personas", tags=["admin"])


def _bad(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "code": code, "detail": detail})


def _active_count(conn) -> int:
    row = fetch_one(conn, "SELECT COUNT(*) AS n FROM personas WHERE is_active = 1")
    return int(row["n"] if row else 0)


@router.get("")
def list_personas(scope: Scope = Depends(get_scope)):
    scope.require_admin()
    with connect() as conn:
        rows = personas.list_personas(conn)
        return {
            "ok": True,
            "items": [personas._row_to_admin(row) for row in rows],
            "active_count": _active_count(conn),
        }


@router.post("")
def create_persona(payload: PersonaIn, scope: Scope = Depends(get_scope)):
    scope.require_admin()
    if not payload.name.strip():
        return _bad(422, "invalid_name", "人设名称不能为空。")
    with connect() as conn:
        persona_id = personas.create_persona(
            conn,
            name=payload.name,
            summary=payload.summary,
            prompt=payload.prompt,
            is_active=payload.is_active,
            is_default=payload.is_default,
            sort_order=payload.sort_order,
            created_by=scope.user_id,
        )
        item = personas.get_persona(conn, persona_id)
        return {"ok": True, "item": item, "message": "人设已创建。"}


@router.patch("/{persona_id}")
def update_persona(persona_id: int, payload: PersonaPatch, scope: Scope = Depends(get_scope)):
    scope.require_admin()
    fields = payload.model_dump(exclude_unset=True)
    with connect() as conn:
        current = personas.get_persona(conn, persona_id)
        if not current:
            return _bad(404, "not_found", "这个人设不存在，可能已经被删除了。")
        if fields.get("is_active") is False and current["is_active"] and _active_count(conn) <= 1:
            return _bad(
                409,
                "last_active",
                "至少要留一个启用中的人设，否则用户点 AI 建议时会没有可用风格。",
            )
        ok = personas.update_persona(conn, persona_id, **fields)
        if not ok:
            return _bad(404, "not_found", "这个人设不存在，可能已经被删除了。")
        item = personas.get_persona(conn, persona_id)
        return {"ok": True, "item": item, "message": "人设已保存，旧建议会自动失效。"}


@router.post("/{persona_id}/default")
def set_default(persona_id: int, scope: Scope = Depends(get_scope)):
    scope.require_admin()
    with connect() as conn:
        current = personas.get_persona(conn, persona_id)
        if not current:
            return _bad(404, "not_found", "这个人设不存在。")
        personas.update_persona(conn, persona_id, is_default=True)
        return {"ok": True, "item": personas.get_persona(conn, persona_id),
                "message": "已设为默认人设。"}


@router.delete("/{persona_id}")
def delete_persona(persona_id: int, scope: Scope = Depends(get_scope)):
    scope.require_admin()
    with connect() as conn:
        current = personas.get_persona(conn, persona_id)
        if not current:
            return _bad(404, "not_found", "这个人设不存在，可能已经被删除了。")
        if current["is_active"] and _active_count(conn) <= 1:
            return _bad(
                409,
                "last_active",
                "这是最后一个启用中的人设，先启用/新建一个再删。",
            )
        personas.delete_persona(conn, persona_id)
        return {"ok": True, "message": "人设已删除。用户下次生成建议时会自动换到默认人设。"}

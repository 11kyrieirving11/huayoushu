"""个人分类记忆的管理接口（阶段 3B.1）。

三条硬约束：
1. 身份只来自服务端会话（`get_scope`），请求里没有 user_id 这个参数可传；
2. 每一条 SQL 都带 `user_id IS ?`，看不到也改不了别人的记忆；
3. 管理员接口不在这里 —— 管理员只能管账号与邀请码，看不到普通用户的
   商户名、商品名或分类记忆。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..db import connect
from ..schemas import MemoryPatchIn
from ..services import category_memory
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api/category-memory", tags=["category-memory"])


def _payload(conn, user_id: int | None) -> dict[str, Any]:
    rules = category_memory.list_rules(conn, user_id)
    return {
        "ok": True,
        "rules": rules,
        "summary": category_memory.memory_summary(conn, user_id),
        "scope_labels": category_memory.SCOPE_LABELS,
        "source_labels": category_memory.SOURCE_LABELS,
        "note": (
            "这里只有你自己明确做过的分类决定（手动改的、确认过的 AI 候选、"
            "导入时你改过的行）。AI 的猜测、Excel 原始分类和程序规则都不会进来。"
        ),
    }


@router.get("")
def list_memory(scope: Scope = Depends(get_scope)):
    with connect() as conn:
        return _payload(conn, scope.user_id)


@router.patch("/{rule_id}")
def update_memory(rule_id: int, payload: MemoryPatchIn, scope: Scope = Depends(get_scope)):
    with connect() as conn:
        rule = category_memory.update_rule(conn, scope.user_id, rule_id, payload.category)
        if not rule:
            raise HTTPException(status_code=404, detail="这条记忆不存在，可能已经被删掉了")
        data = _payload(conn, scope.user_id)
    data["rule"] = rule
    data["message"] = f"已改成「{payload.category}」，之后遇到同一个商户/商品会用它。"
    return data


@router.delete("/{rule_id}")
def delete_memory(rule_id: int, scope: Scope = Depends(get_scope)):
    with connect() as conn:
        removed = category_memory.delete_rule(conn, scope.user_id, rule_id)
        if not removed:
            raise HTTPException(status_code=404, detail="这条记忆不存在，可能已经被删掉了")
        data = _payload(conn, scope.user_id)
    data["deleted"] = 1
    data["message"] = "这条记忆已经删掉了，之后不会再自动填这个分类。"
    return data


@router.delete("")
def clear_memory(scope: Scope = Depends(get_scope)):
    with connect() as conn:
        removed = category_memory.clear_all(conn, scope.user_id)
        data = _payload(conn, scope.user_id)
    data["deleted"] = removed
    data["message"] = (
        f"已清除 {removed} 条分类记忆。账单本身没有动。" if removed else "本来就没有分类记忆。"
    )
    return data

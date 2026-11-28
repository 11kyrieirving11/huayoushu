"""统计接口（阶段 2C）：只返回算好的数字，前端不自己算金额。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import db
from ..services import plans as plans_service
from ..services import stats as stats_service
from ..services import consumption_preferences
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api/stats", tags=["stats"])


def _validate_range(start: str | None, end: str | None) -> None:
    for value, label in ((start, "开始日期"), (end, "结束日期")):
        if value and (len(value) != 10 or value[4] != "-" or value[7] != "-"):
            raise HTTPException(status_code=422, detail=f"{label}要写成 2026-10-01 这种格式")
    if start and end and start > end:
        raise HTTPException(status_code=422, detail="开始日期不能晚于结束日期")


@router.get("/summary")
def summary(
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    platform: str | None = Query(default=None),
    source: str | None = Query(default=None),
    category: str | None = Query(default=None),
    scope: Scope = Depends(get_scope),
):
    _validate_range(start, end)
    with db.connect() as conn:
        preferences = consumption_preferences.get(conn, scope.user_id)
        data = stats_service.build_summary(
            conn,
            user_id=scope.user_id,
            start=start,
            end=end,
            platform=platform,
            source=source,
            category=category,
            **preferences,
        )
        ctx = plans_service.context(conn, scope.user_id)
    budget = ctx["budget"]
    return {
        "ok": True,
        "summary": data,
        "consumption_preferences": preferences,
        "budget": {
            "has_plan": budget.get("has_plan", False),
            "available_cents": budget.get("totals", {}).get("available_cents"),
            "consumption_vs_budget": budget.get("allocation", {}),
        },
        "note": "金额和笔数都是后端按全量记录算出来的；图表只是把同一份数字画出来。",
    }

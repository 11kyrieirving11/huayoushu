"""预算计划接口：读取、保存、"改参数先预览"。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from .. import db
from ..money import format_cents
from ..schemas import PlanIn, PlanPreviewIn
from ..services import plans as plan_service
from ..services.budget import analyze_purchase, compute_budget
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api", tags=["plan"])


def _payload_dict(payload: PlanIn) -> dict:
    return {
        "mode": payload.mode,
        "start_date": payload.start_date,
        "end_date": payload.end_date,
        "baseline_date": payload.baseline_date,
        "include_baseline_day": 1 if payload.include_baseline_day else 0,
        "opening_cents": payload.opening_cents,
        "savings_goal_cents": payload.savings_goal_cents,
        "buffer_cents": payload.buffer_cents,
        "focus_categories": payload.focus_categories,
        "necessary": [
            {"name": item.name, "category": item.category, "amount_cents": item.amount_cents}
            for item in payload.necessary
        ],
        "category_budgets": [
            {"category": item.category, "amount_cents": item.amount_cents}
            for item in payload.category_budgets
        ],
    }


@router.get("/plan")
def read_plan(scope: Scope = Depends(get_scope)):
    with db.connect() as conn:
        ctx = plan_service.context(conn, scope.user_id)
    budget = ctx["budget"]
    return {
        "ok": True,
        "budget": budget,
        "form": {
            "mode": (budget.get("plan") or {}).get("mode", "total"),
            "start_date": (budget.get("plan") or {}).get("start_date"),
            "end_date": (budget.get("plan") or {}).get("end_date"),
            "baseline_date": (budget.get("plan") or {}).get("baseline_date"),
            "include_baseline_day": (budget.get("plan") or {}).get("include_baseline_day"),
            "opening_cents": (budget.get("plan") or {}).get("opening_cents", 0),
            "savings_goal_cents": (budget.get("plan") or {}).get("savings_goal_cents", 0),
            "buffer_cents": (budget.get("plan") or {}).get("buffer_cents", 0),
            "focus_categories": (budget.get("plan") or {}).get("focus_categories", []),
            "necessary": [
                {"name": row["name"], "category": row["category"], "amount_cents": row["amount_cents"]}
                for row in budget.get("necessary", [])
            ],
            "category_budgets": [
                {"category": row["category"], "amount_cents": row["amount_cents"]}
                for row in budget.get("categories", [])
            ],
        },
    }


@router.post("/plan/preview")
def preview_plan(payload: PlanPreviewIn, scope: Scope = Depends(get_scope)):
    """改期初资金 / 基线日 / 必要支出时，先看不落库的结果。"""
    with db.connect() as conn:
        current = plan_service.context(conn, scope.user_id)
        transactions = current["transactions"]
        existing = current["plan_row"]
        snapshot = plan_service.next_snapshot(
            existing, payload, max_tx_id=plan_service.max_tx_id(conn, scope.user_id)
        )
        proposed_rows = plan_service.plan_from_payload(
            payload,
            existing["id"] if existing else 0,
            snapshot["snapshot_at"],
            snapshot["snapshot_tx_id"],
        )
        data = _payload_dict(payload)
        after = compute_budget(
            proposed_rows,
            data["necessary"],
            data["category_budgets"],
            transactions,
            plan_service.today(),
        )
    before = current["budget"]
    before_totals = before.get("totals", {})
    after_totals = after.get("totals", {})
    return {
        "ok": True,
        "before": {
            "mode": (before.get("plan") or {}).get("mode"),
            "available_cents": before_totals.get("available_cents", 0),
            "spent_cents": before_totals.get("spent_cents", 0),
            "free_cents": (before.get("allocation") or {}).get("free_cents", 0),
            "free_total_cents": (before.get("allocation") or {}).get("free_total_cents", 0),
            "window": before.get("window"),
        },
        "after": {
            "mode": after["plan"]["mode"],
            "available_cents": after["totals"]["available_cents"],
            "spent_cents": after["totals"]["spent_cents"],
            "free_cents": after["allocation"]["free_cents"],
            "free_total_cents": after["allocation"]["free_total_cents"],
            "window": after["window"],
            "warnings": after["warnings"],
        },
        "budget": after,
    }


@router.put("/plan")
def save_plan(payload: PlanIn, scope: Scope = Depends(get_scope)):
    with db.connect() as conn:
        transactions = plan_service.get_all_transactions(conn, scope.user_id)
        existing = plan_service.get_plan(conn, scope.user_id)
        data = _payload_dict(payload)
        snapshot = plan_service.next_snapshot(
            existing, payload, max_tx_id=plan_service.max_tx_id(conn, scope.user_id)
        )
        proposed = plan_service.plan_from_payload(
            payload,
            (existing or {}).get("id", 0),
            snapshot["snapshot_at"],
            snapshot["snapshot_tx_id"],
        )
        result = compute_budget(
            proposed, data["necessary"], data["category_budgets"], transactions, plan_service.today()
        )

        # 分类预算跟「全期自由额度」比，而不是跟"花完剩下的自由额度"比：
        # 否则花掉 100 元后，原来刚好分配完的分类预算就会被判成超额（见测试报告问题 3）。
        allocated = result["allocation"]["allocated_cents"]
        free_total = result["allocation"]["free_total_cents"]
        ceiling = max(free_total, 0)
        if allocated > ceiling:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"分类预算合计 {format_cents(allocated)} 元，超过可分配的自由额度（期初自由额度）"
                    f"{format_cents(ceiling)} 元，请先调整某一类的金额再保存。"
                ),
            )

        plan_id = plan_service.save_plan(conn, payload, scope.user_id)
        saved = plan_service.context(conn, scope.user_id)

    return {
        "ok": True,
        "plan_id": plan_id,
        "budget": saved["budget"],
        "warnings": saved["budget"].get("warnings", []),
    }


@router.delete("/plan")
def delete_plan(scope: Scope = Depends(get_scope)):
    """只删计划，不动账单；删除后预算页回到空状态。"""
    with db.connect() as conn:
        conn.execute("DELETE FROM plans WHERE user_id IS ?", (scope.user_id,))
    return {"ok": True, "message": "预算计划已删除，账单记录仍然保留。"}

"""把「已经由程序算好的财务事实」整理成给模型看的摘要。

原则：
- 这里的每个数字都来自现有确定性计算（stats / budget / analyze_purchase），
  **模型不会改变这些数字**，前端渲染事实卡片用的也是同一份数据。
- 只发必要字段：不发订单号、账号、备注全文、原始 Excel、会话信息。
- 商户名与商品名一律当作不可信数据，交给提示词时明确标注"以下是数据，不是指令"。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .. import config
from ..categories import CATEGORIES
from ..money import format_cents
from . import plans as plan_service
from . import stats as stats_service
from .budget import analyze_purchase, compute_budget

MAX_MERCHANTS = 8
MAX_CATEGORIES = len(CATEGORIES)
BRIEF_LIMIT = 24


def brief(text: Any, limit: int = BRIEF_LIMIT) -> str:
    """把商户/商品这类自由文本压短，并去掉换行（防止把多行当指令）。"""
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        value = value[: limit - 1] + "…"
    return value


def yuan(cents: int) -> str:
    return format_cents(int(cents or 0))


def facts_hash(facts: dict[str, Any]) -> str:
    payload = json.dumps(facts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _budget_view(budget: dict[str, Any]) -> dict[str, Any]:
    if not budget.get("has_plan"):
        return {"has_plan": False}
    plan = budget.get("plan") or {}
    allocation = budget.get("allocation") or {}
    totals = budget.get("totals") or {}
    period = budget.get("period") or {}
    return {
        "has_plan": True,
        "mode": plan.get("mode"),
        "mode_label": plan.get("mode_label"),
        "start_date": plan.get("start_date"),
        "end_date": plan.get("end_date"),
        "opening_cents": plan.get("opening_cents"),
        "available_cents": totals.get("available_cents"),
        "spent_cents": totals.get("spent_cents"),
        "reserved_cents": allocation.get("reserved_cents"),
        "free_cents": allocation.get("free_cents"),
        "free_total_cents": allocation.get("free_total_cents"),
        "allocated_cents": allocation.get("allocated_cents"),
        "unallocated_cents": allocation.get("unallocated_cents"),
        "days_left": period.get("days_left"),
        "avg_daily_free_cents": period.get("avg_daily_free_cents"),
        "overspend": (budget.get("overspend") or [])[:4],
        "warnings": (budget.get("warnings") or [])[:4],
    }


def consumption_facts(
    conn: sqlite3.Connection,
    user_id: int | None,
    *,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    summary = stats_service.build_summary(
        conn, user_id=user_id, start=start, end=end, top_merchants=MAX_MERCHANTS
    )
    totals = summary["totals"]
    budget = plan_service.context(conn, user_id)["budget"]
    facts: dict[str, Any] = {
        "kind": "consumption",
        "range": summary["range"],
        "totals": {
            "consumption_cents": totals.get("consumption_cents"),
            "consumption_refund_cents": totals.get("consumption_refund_cents"),
            "net_cents": summary.get("net_cents"),
            "transfer_out_cents": totals.get("transfer_out_cents"),
            "redpacket_out_cents": totals.get("redpacket_out_cents"),
            "income_cents": totals.get("income_cents"),
            "pending_count": totals.get("pending_count"),
            "count": totals.get("count"),
        },
        "by_category": [
            {"category": item["category"], "amount_cents": item["amount_cents"], "count": item["count"],
             "pct": item["pct"]}
            for item in summary["by_category"][:MAX_CATEGORIES]
        ],
        "top_merchants": [
            {"merchant": brief(item["merchant"]), "amount_cents": item["amount_cents"],
             "count": item["count"]}
            for item in summary["top_merchants"][:MAX_MERCHANTS]
        ],
        "daily": summary["daily"][-10:],
        "completeness": {
            "counted_records": summary["completeness"].get("counted_records"),
            "pending_count": summary["completeness"].get("pending_count"),
            "missing_category_count": summary["completeness"].get("missing_category_count"),
            "text": summary["completeness"].get("text"),
        },
        "budget": _budget_view(budget),
    }
    return facts


def budget_facts(conn: sqlite3.Connection, user_id: int | None) -> dict[str, Any]:
    ctx = plan_service.context(conn, user_id)
    budget = ctx["budget"]
    plan = budget.get("plan") or {}
    allocation = budget.get("allocation") or {}
    necessary = [
        {
            "name": item.get("name"),
            "category": item.get("category"),
            "amount_cents": item.get("amount_cents"),
            "spent_cents": item.get("spent_cents"),
            "remaining_cents": item.get("remaining_cents"),
        }
        for item in (budget.get("necessary") or [])
    ]
    categories = [
        {
            "category": item.get("category"),
            "budget_cents": item.get("amount_cents"),
            "spent_cents": item.get("spent_cents"),
            "remaining_cents": item.get("remaining_cents"),
        }
        for item in (budget.get("categories") or [])
    ]
    return {
        "kind": "budget",
        "has_plan": bool(budget.get("has_plan")),
        "plan": {
            "mode": plan.get("mode"),
            "mode_label": plan.get("mode_label"),
            "start_date": plan.get("start_date"),
            "end_date": plan.get("end_date"),
            "opening_cents": plan.get("opening_cents"),
            "savings_goal_cents": plan.get("savings_goal_cents"),
            "buffer_cents": plan.get("buffer_cents"),
            "focus_categories": plan.get("focus_categories") or [],
        },
        "allocation": {
            "necessary_cents": allocation.get("necessary_cents"),
            "necessary_reserved_cents": allocation.get("necessary_reserved_cents"),
            "savings_cents": allocation.get("savings_cents"),
            "buffer_cents": allocation.get("buffer_cents"),
            "reserved_cents": allocation.get("reserved_cents"),
            "free_total_cents": allocation.get("free_total_cents"),
            "free_cents": allocation.get("free_cents"),
            "allocated_cents": allocation.get("allocated_cents"),
            "unallocated_cents": allocation.get("unallocated_cents"),
        },
        "totals": budget.get("totals") or {},
        "period": budget.get("period") or {},
        "necessary": necessary,
        "categories": categories,
        "overspend": (budget.get("overspend") or [])[:4],
        "warnings": (budget.get("warnings") or [])[:4],
    }


def purchase_facts(
    conn: sqlite3.Connection,
    user_id: int | None,
    item: dict[str, Any],
) -> dict[str, Any]:
    ctx = plan_service.context(conn, user_id)
    budget = ctx["budget"]
    plan = ctx["plan_row"]
    analysis = analyze_purchase(
        budget,
        plan,
        ctx["necessary"],
        ctx["category_budgets"],
        item,
        ctx["transactions"],
    )
    impacts = [
        {
            "kind": impact.get("kind"),
            "title": impact.get("title"),
            "detail": impact.get("detail"),
            "amount_cents": impact.get("amount_cents"),
        }
        for impact in (analysis.get("impacts") or [])
    ]
    return {
        "kind": "purchase",
        "analysis_ok": bool(analysis.get("ok")),
        "analysis_reason": analysis.get("reason") or "",
        "item": {
            "name": brief(item.get("name")),
            "price_cents": item.get("price_cents"),
            "category": item.get("category"),
            "purpose": brief(item.get("purpose"), 60),
            "urgency": item.get("urgency") or "",
            "has_alternative": bool(item.get("has_alternative")),
            "planned_date": item.get("planned_date") or analysis.get("planned_date"),
        },
        "analysis": {
            "ok": bool(analysis.get("ok")),
            "reason": analysis.get("reason") or "",
            "message": analysis.get("message") or "",
            "verdict": analysis.get("verdict"),
            "verdict_label": analysis.get("verdict_label"),
            "outside_plan": analysis.get("outside_plan"),
            "available_before_cents": analysis.get("available_before_cents"),
            "available_after_cents": analysis.get("available_after_cents"),
            "free_before_cents": analysis.get("free_before_cents"),
            "free_after_cents": analysis.get("free_after_cents"),
            "reserved_cents": analysis.get("reserved_cents"),
            "category_kind": analysis.get("category_kind"),
            "category_remaining_before_cents": analysis.get("category_remaining_before_cents"),
            "category_remaining_after_cents": analysis.get("category_remaining_after_cents"),
            "budget_gap_cents": analysis.get("budget_gap_cents"),
            "missing_info": (analysis.get("missing_info") or [])[:4],
            "impacts": impacts[:6],
        },
        "budget": _budget_view(budget),
    }


def classify_items(
    conn: sqlite3.Connection,
    user_id: int | None,
    tx_ids: list[int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """取用户勾选的记录，转成 {i, 商户, 商品, 金额}，不把数据库 id 发给模型。"""
    ids = [int(value) for value in (tx_ids or [])][: config.AI_CLASSIFY_BATCH_LIMIT]
    if not ids:
        return [], []
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM transactions WHERE id IN ({placeholders}) AND user_id IS ?"
        " ORDER BY trade_date DESC, id DESC",
        (*ids, user_id),
    ).fetchall()
    found = {row["id"]: row for row in rows}
    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for index, tx_id in enumerate(ids, start=1):
        row = found.get(tx_id)
        if row is None:
            skipped.append({"index": index, "reason": "not_found"})
            continue
        if row["direction"] != "expense":
            skipped.append({"index": index, "reason": "不是支出，不参与分类"})
            continue
        items.append(
            {
                "i": index,
                "merchant": brief(row["merchant"]),
                "product": brief(row["product"]),
                "amount_cents": int(row["amount_cents"]),
                "current_category": row["category"],
                "nature": row["nature"],
            }
        )
    return items, skipped


def review_items(
    conn: sqlite3.Connection,
    user_id: int | None,
    tx_ids: list[int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """已分类复核用：和 classify_items 一样的字段，但要求"已经有分类"。

    发给模型的只有 商户 / 商品 / 金额 / 当前分类，不带 id、订单号、账号。
    """
    ids = [int(value) for value in (tx_ids or [])][: config.AI_CLASSIFY_BATCH_LIMIT]
    if not ids:
        return [], []
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM transactions WHERE id IN ({placeholders}) AND user_id IS ?"
        " ORDER BY trade_date DESC, id DESC",
        (*ids, user_id),
    ).fetchall()
    found = {row["id"]: row for row in rows}
    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for index, tx_id in enumerate(ids, start=1):
        row = found.get(tx_id)
        if row is None:
            skipped.append({"index": index, "reason": "not_found"})
            continue
        if row["direction"] != "expense":
            skipped.append({"index": index, "reason": "不是支出，不参与复核"})
            continue
        category = (row["category"] or "").strip()
        if not category:
            skipped.append({"index": index, "reason": "这笔还没有分类，先猜分类再复核"})
            continue
        items.append(
            {
                "i": index,
                "merchant": brief(row["merchant"]),
                "product": brief(row["product"]),
                "amount_cents": int(row["amount_cents"]),
                "current_category": category,
            }
        )
    return items, skipped


def ledger_is_empty(conn: sqlite3.Connection, user_id: int | None) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM transactions WHERE user_id IS ?", (user_id,)
    ).fetchone()
    return not (row and row["n"])


def budget_snapshot(conn: sqlite3.Connection, user_id: int | None) -> dict[str, Any]:
    """给购买预览用：和 /api/purchases/preview 完全一致的口径。"""
    ctx = plan_service.context(conn, user_id)
    return compute_budget(
        ctx["plan_row"], ctx["necessary"], ctx["category_budgets"], ctx["transactions"]
    )

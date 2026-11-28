"""消费概览接口：程序负责统计，AI（阶段 3）只负责解释。"""

from __future__ import annotations

from collections import defaultdict

from fastapi import APIRouter, Depends

from .. import db
from ..services import plans as plan_service
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api", tags=["overview"])


@router.get("/overview")
def overview(scope: Scope = Depends(get_scope)):
    with db.connect() as conn:
        ctx = plan_service.context(conn, scope.user_id)
        transactions = ctx["transactions"]
        budget = ctx["budget"]

    expense_total = 0
    refund_total = 0
    income_total = 0
    transfer_total = 0
    failed_count = 0
    closed_count = 0
    pending_count = 0
    pending_expense = 0
    by_category: dict[str, int] = defaultdict(int)
    by_merchant: dict[str, int] = defaultdict(int)
    merchant_count: dict[str, int] = defaultdict(int)
    by_source: dict[str, int] = defaultdict(int)
    dates: list[str] = []
    has_demo = False

    for tx in transactions:
        if int(tx.get("is_demo") or 0):
            has_demo = True
        by_source[tx["source"]] = by_source.get(tx["source"], 0) + 1
        status = tx["status"]
        direction = tx["direction"]
        amount = int(tx["amount_cents"])

        if status == "failed":
            failed_count += 1
            continue
        if status == "closed":
            closed_count += 1
            continue
        if status == "pending":
            pending_count += 1
            if direction == "expense":
                pending_expense += amount
            continue

        dates.append(tx["trade_date"])
        if direction == "expense":
            expense_total += amount
            by_category[tx["category"]] += amount
            merchant = (tx["merchant"] or "未填写商户").strip() or "未填写商户"
            by_merchant[merchant] += amount
            merchant_count[merchant] += 1
        elif direction == "refund":
            refund_total += amount
            by_category[tx["category"]] -= amount
        elif direction == "income":
            income_total += amount
        elif direction == "transfer":
            transfer_total += amount

    net_categories = [
        {"category": category, "amount_cents": amount}
        for category, amount in by_category.items()
        if amount > 0
    ]
    net_categories.sort(key=lambda row: -row["amount_cents"])
    net_total = sum(row["amount_cents"] for row in net_categories)

    top_items = [
        {"merchant": merchant, "amount_cents": amount, "count": merchant_count[merchant]}
        for merchant, amount in sorted(by_merchant.items(), key=lambda kv: -kv[1])[:5]
    ]

    coverage = {
        "first_date": min(dates) if dates else None,
        "last_date": max(dates) if dates else None,
        "counted_count": len(dates),
    }

    if not dates:
        completeness_text = "还没有已确认的账单，无法判断消费结构。"
    elif has_demo:
        completeness_text = "当前包含模拟演示数据，只用于体验流程，不代表真实消费。"
    else:
        completeness_text = "数据完整性尚未确认：这里的统计只覆盖你已录入或已导入的账单，并不代表整月全部流水。"

    return {
        "ok": True,
        "budget": budget,
        "totals": {
            "expense_cents": expense_total,
            "refund_cents": refund_total,
            "income_cents": income_total,
            "transfer_cents": transfer_total,
            "net_expense_cents": expense_total - refund_total,
            "failed_count": failed_count,
            "closed_count": closed_count,
            "pending_count": pending_count,
            "pending_expense_cents": pending_expense,
            "counted_count": len(dates),
        },
        "by_category": net_categories,
        "net_total_cents": net_total,
        "top_items": top_items,
        "coverage": coverage,
        "by_source": [{"source": source, "count": count} for source, count in by_source.items()],
        "has_demo": has_demo,
        "completeness_text": completeness_text,
        "ai": {
            "configured": False,
            "note": "阶段 1 未接入模型服务，页面上的说明文字全部由程序规则生成。",
        },
    }

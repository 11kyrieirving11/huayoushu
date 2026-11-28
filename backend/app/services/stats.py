"""消费统计（阶段 2C）。

分工很简单：**金额和笔数只由这里算**，前端只负责把数字画出来，
模型（第三阶段）只能解释这些数字，不能自己算一个。

口径要点：
1. 统计只认"已确认"的记录：status = success；
2. 「收支方向」和「交易性质」是两个维度，各自统计，互不吃掉：
   - 方向决定钱往哪边走：expense=钱出去、income=钱进来、refund=钱退回来；
   - 性质决定这笔钱算什么：转账、红包、提现、充值都不是消费，但**收到**的转账/红包照样计入收入；
3. 消费 = direction=expense 且 nature 属于"消费用途"（consumption / other）。
   转账、红包、提现、充值、账户内部流转都是钱真的动了，但**不是消费**，
   它们不进分类占比，只影响可用资金（预算那边会算）；
4. 退款要按"退的是什么"分开（`platform.refund_scope_of_row`）：
   - 消费退款 → 抵扣消费（net_cents = 消费 − 消费退款）；
   - 红包退回、转账退回 → 只记"非消费资金退回"，**不抵扣消费**；
   - 认不出来的 → 挂起，不进净消费，用 `refund_note` 提示待核对；
   净消费可以为负（跨期消费退款），如实显示，不做下界保护；
5. 所有百分比都基于**同一份全量数据**，不看当前分页；分类占比按**退款前**的消费金额计算。
"""

from __future__ import annotations

from typing import Any, Iterable

from ..categories import DEFAULT_CATEGORY
from .. import db as db_module
from . import platform as platform_mod
from .category_rules import CATEGORY_SOURCES

CONSUMPTION_NATURES = ("consumption", "other")
NATURE_LABELS = {
    "consumption": "消费",
    "transfer": "转账",
    "redpacket": "红包",
    "refund": "退款",
    "topup": "充值",
    "withdraw": "提现",
    "internal": "账户内部流转",
    "other": "其他",
}
SOURCE_LABELS = {
    "manual": "手动录入",
    "excel": "Excel 导入",
    "screenshot": "截图识别",
    "purchase_confirm": "确认购买",
}
PLATFORM_LABELS = {
    "alipay": "支付宝",
    "wechat": "微信",
    "other": "其他平台",
    "unknown": "不确定",
}


def _month_of(trade_date: str) -> str:
    return (trade_date or "")[:7]


def _day_of(trade_date: str) -> str:
    return (trade_date or "")[:10]


def filter_transactions(
    rows: Iterable[dict[str, Any]],
    *,
    start: str | None = None,
    end: str | None = None,
    platform: str | None = None,
    source: str | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    result = []
    for row in rows:
        trade_date = row.get("trade_date") or ""
        if start and trade_date < start:
            continue
        if end and trade_date > end:
            continue
        if platform and (row.get("external_platform") or "unknown") != platform:
            continue
        if source and row.get("source") != source:
            continue
        if category and row.get("category") != category:
            continue
        result.append(row)
    return result


def build_summary(
    conn,
    user_id: int | None = None,
    *,
    start: str | None = None,
    end: str | None = None,
    platform: str | None = None,
    source: str | None = None,
    category: str | None = None,
    top_merchants: int = 10,
    include_income: bool = False,
    include_transfer: bool = False,
) -> dict[str, Any]:
    all_rows = db_module.fetch_all(
        conn,
        "SELECT * FROM transactions WHERE user_id IS ? ORDER BY trade_date, id",
        (user_id,),
    )
    rows = filter_transactions(
        all_rows, start=start, end=end, platform=platform, source=source, category=category
    )

    totals = {
        # 支出：所有「钱从口袋出去」的成功记录（含转账、红包、提现这些非消费支出）
        "expense_cents": 0,
        # 消费：只算 nature 属于消费用途的支出
        "consumption_cents": 0,
        "included_income_cents": 0,
        "included_transfer_cents": 0,
        # 退款按「退的是什么」分开：只有消费退款能抵扣消费
        "refund_cents": 0,  # = consumption_refund_cents，保留旧键名
        "consumption_refund_cents": 0,
        "non_consumption_refund_cents": 0,
        "refund_unclear_cents": 0,
        "refund_total_cents": 0,
        # 收入：所有「钱进来」的成功记录（含收到的转账、红包）
        "income_cents": 0,
        # 转账 / 红包：流出、流入、退回分别记，避免把收到的钱当成花出去的钱
        "transfer_out_cents": 0,
        "transfer_in_cents": 0,
        "transfer_refund_cents": 0,
        "redpacket_out_cents": 0,
        "redpacket_in_cents": 0,
        "redpacket_refund_cents": 0,
        "internal_out_cents": 0,
        "internal_in_cents": 0,
        # 兼容旧键：transfer_cents / redpacket_cents 表示「流出」，internal_cents 表示钱包内部流转合计
        "transfer_cents": 0,
        "redpacket_cents": 0,
        "internal_cents": 0,
        "count": len(rows),
        "consumption_count": 0,
        "pending_count": 0,
        "failed_count": 0,
        "closed_count": 0,
        "refund_unclear_count": 0,
    }
    by_category: dict[str, dict[str, Any]] = {}
    by_nature: dict[str, dict[str, Any]] = {}
    by_merchant: dict[str, dict[str, Any]] = {}
    by_platform: dict[str, int] = {}
    by_source: dict[str, int] = {}
    by_category_source: dict[str, int] = {}
    daily: dict[str, int] = {}
    monthly: dict[str, dict[str, int]] = {}
    missing_category = 0
    unmatched_hint = 0
    refund_detail: list[dict[str, Any]] = []

    def include_extra_as_consumption(row: dict[str, Any], label: str, amount: int) -> None:
        """Include opted-in cash flows in consumption charts without changing source rows."""
        totals["consumption_cents"] += amount
        totals["consumption_count"] += 1
        category = label
        entry = by_category.setdefault(category, {"category": category, "amount_cents": 0, "count": 0})
        entry["amount_cents"] += amount
        entry["count"] += 1
        merchant = (row.get("merchant") or "（未填写商户）").strip() or "（未填写商户）"
        shop = by_merchant.setdefault(merchant, {"merchant": merchant, "amount_cents": 0, "count": 0})
        shop["amount_cents"] += amount
        shop["count"] += 1
        day = _day_of(row.get("trade_date") or "")
        daily[day] = daily.get(day, 0) + amount
        month = monthly.setdefault(
            _month_of(row.get("trade_date") or ""),
            {"expense_cents": 0, "refund_cents": 0, "other_refund_cents": 0},
        )
        month["expense_cents"] += amount

    for row in rows:
        direction = row.get("direction")
        status = row.get("status")
        nature = row.get("nature") or "other"
        amount = int(row.get("amount_cents") or 0)
        trade_date = row.get("trade_date") or ""

        by_platform[row.get("external_platform") or "unknown"] = (
            by_platform.get(row.get("external_platform") or "unknown", 0) + 1
        )
        by_source[row.get("source") or "manual"] = by_source.get(row.get("source") or "manual", 0) + 1

        if status == "pending":
            totals["pending_count"] += 1
        if status == "failed":
            totals["failed_count"] += 1
        if status == "closed":
            totals["closed_count"] += 1
        if status != "success":
            continue

        bucket = by_nature.setdefault(
            nature,
            {
                "nature": nature,
                "label": NATURE_LABELS.get(nature, nature),
                "out_cents": 0,
                "in_cents": 0,
                "refund_cents": 0,
                "amount_cents": 0,  # 兼容旧字段：等于 out_cents
                "count": 0,
            },
        )
        bucket["count"] += 1

        # 「收支方向」和「交易性质」是两个维度，不能互相吃掉：
        # 收到的转账既是「收入」也是「转账」，两边都要记（2C 验收问题一）。
        if direction == "expense":
            # 支出总额：只要钱从口袋出去了就算（里面可能混着转账、红包、提现）
            totals["expense_cents"] += amount
            bucket["out_cents"] += amount
            bucket["amount_cents"] += amount
            if nature == "transfer":
                totals["transfer_out_cents"] += amount
                if include_transfer:
                    totals["included_transfer_cents"] += amount
                    include_extra_as_consumption(row, "转账", amount)
            elif nature == "redpacket":
                totals["redpacket_out_cents"] += amount
            elif nature in ("withdraw", "topup", "internal"):
                totals["internal_out_cents"] += amount
            elif nature in CONSUMPTION_NATURES:
                totals["consumption_cents"] += amount
                totals["consumption_count"] += 1
                cat = row.get("category") or DEFAULT_CATEGORY
                entry = by_category.setdefault(
                    cat, {"category": cat, "amount_cents": 0, "count": 0}
                )
                entry["amount_cents"] += amount
                entry["count"] += 1
                merchant = (row.get("merchant") or "").strip() or "（未填商户）"
                shop = by_merchant.setdefault(
                    merchant, {"merchant": merchant, "amount_cents": 0, "count": 0}
                )
                shop["amount_cents"] += amount
                shop["count"] += 1
                daily[_day_of(trade_date)] = daily.get(_day_of(trade_date), 0) + amount
                month = monthly.setdefault(
                    _month_of(trade_date),
                    {"expense_cents": 0, "refund_cents": 0, "other_refund_cents": 0},
                )
                month["expense_cents"] += amount
                # 「还没分类」只数真正落在「其他」兜底里的记录：
                # 手工录入自己选了分类、平台分类映射过来的，都不该被算进去。
                if cat == DEFAULT_CATEGORY and (row.get("category_source") or "default") != "user":
                    missing_category += 1
        elif direction == "income":
            # 收到的钱：性质是转账还是红包都照样算收入；它们只是不进消费口径
            totals["income_cents"] += amount
            bucket["in_cents"] += amount
            if nature == "transfer":
                totals["transfer_in_cents"] += amount
            elif nature == "redpacket":
                totals["redpacket_in_cents"] += amount
            elif nature in ("withdraw", "topup", "internal"):
                totals["internal_in_cents"] += amount
            if include_income:
                totals["included_income_cents"] += amount
                include_extra_as_consumption(row, "收入", amount)
            elif include_transfer and nature == "transfer":
                totals["included_transfer_cents"] += amount
                include_extra_as_consumption(row, "转账", amount)
        elif direction == "refund":
            # 退款要分清退的是什么：消费退款才抵扣消费；
            # 红包/转账退回只记在"非消费资金退回"，性质不明就挂起等用户核对。
            scope, basis = platform_mod.refund_scope_of_row(row)
            totals["refund_total_cents"] += amount
            bucket["refund_cents"] += amount
            refund_detail.append(
                {
                    "id": row.get("id"),
                    "trade_date": trade_date,
                    "merchant": (row.get("merchant") or "").strip(),
                    "amount_cents": amount,
                    "nature": nature,
                    "scope": scope,
                    "scope_label": platform_mod.REFUND_SCOPE_LABELS.get(scope, scope),
                    "basis": basis,
                    "counted_in_net": scope == "consumption",
                }
            )
            if scope == "consumption":
                totals["consumption_refund_cents"] += amount
                month = monthly.setdefault(
                    _month_of(trade_date),
                    {"expense_cents": 0, "refund_cents": 0, "other_refund_cents": 0},
                )
                month["refund_cents"] += amount
            elif scope == "unknown":
                totals["refund_unclear_cents"] += amount
                totals["refund_unclear_count"] += 1
                unmatched_hint += 1
            else:
                totals["non_consumption_refund_cents"] += amount
                if scope == "transfer":
                    totals["transfer_refund_cents"] += amount
                elif scope == "redpacket":
                    totals["redpacket_refund_cents"] += amount
                month = monthly.setdefault(
                    _month_of(trade_date),
                    {"expense_cents": 0, "refund_cents": 0, "other_refund_cents": 0},
                )
                month["other_refund_cents"] += amount
        elif direction == "transfer":
            # 方向就写着"转账"、没有更多信息：按流出记，说明里讲清楚这是"钱动了但不是消费"
            totals["transfer_out_cents"] += amount
            bucket["out_cents"] += amount
            bucket["amount_cents"] += amount
            if include_transfer:
                totals["included_transfer_cents"] += amount
                include_extra_as_consumption(row, "转账", amount)

        category_source = row.get("category_source") or "default"
        by_category_source[category_source] = by_category_source.get(category_source, 0) + 1

    # 旧键名保持兼容：refund_cents = 能抵扣消费的退款；transfer/redpacket 旧键 = 流出
    totals["refund_cents"] = totals["consumption_refund_cents"]
    totals["transfer_cents"] = totals["transfer_out_cents"]
    totals["redpacket_cents"] = totals["redpacket_out_cents"]
    totals["internal_cents"] = totals["internal_out_cents"] + totals["internal_in_cents"]
    # 净消费 = 消费 − 消费退款；红包/转账退回不参与，性质不明的退款也不参与（挂起等核对）。
    # 跨期退款确实可能让净消费为负，这里如实保留，不做下界保护。
    net_cents = totals["consumption_cents"] - totals["consumption_refund_cents"]
    categories = sorted(by_category.values(), key=lambda item: (-item["amount_cents"], item["category"]))
    for item in categories:
        item["pct"] = (
            round(item["amount_cents"] * 100 / totals["consumption_cents"], 1)
            if totals["consumption_cents"]
            else 0.0
        )
    merchants = sorted(by_merchant.values(), key=lambda item: (-item["amount_cents"], item["merchant"]))
    if len(merchants) > top_merchants:
        # 剩下的合并成一条，避免"前 10 加起来不等于总额"这种对不上账的感觉
        rest = merchants[top_merchants:]
        merchants = merchants[:top_merchants] + [
            {
                "merchant": f"其他 {len(rest)} 个商户",
                "amount_cents": sum(item["amount_cents"] for item in rest),
                "count": sum(item["count"] for item in rest),
                "grouped": True,
            }
        ]

    dates = [row.get("trade_date") for row in rows if row.get("trade_date")]
    range_info = {
        "start": start or (min(dates) if dates else None),
        "end": end or (max(dates) if dates else None),
        "count": len(rows),
        "filtered": bool(start or end or platform or source or category),
    }

    completeness = {
        "total_records": len(all_rows),
        "counted_records": totals["count"],
        "pending_count": totals["pending_count"],
        "missing_category_count": missing_category,
        "has_demo": any(int(row.get("is_demo") or 0) == 1 for row in rows),
        "by_platform": [
            {"platform": key, "label": PLATFORM_LABELS.get(key, key), "count": value}
            for key, value in sorted(by_platform.items(), key=lambda item: -item[1])
        ],
        "by_source": [
            {"source": key, "label": SOURCE_LABELS.get(key, key), "count": value}
            for key, value in sorted(by_source.items(), key=lambda item: -item[1])
        ],
        "by_category_source": [
            {"source": key, "label": CATEGORY_SOURCES.get(key, key), "count": value}
            for key, value in sorted(by_category_source.items(), key=lambda item: -item[1])
        ],
        "text": (
            "这些数字只覆盖你已经录入或导入的账单，不代表整月全部流水。"
            if not rows
            else (
                f"统计范围是 {range_info['start']} 到 {range_info['end']} 共 {len(rows)} 笔已录入记录；"
                "没导入的消费不会出现在这里。"
            )
        ),
    }

    return {
        "range": range_info,
        "consumption_preferences": {
            "include_income": include_income,
            "include_transfer": include_transfer,
        },
        "totals": totals,
        "net_cents": net_cents,
        "by_category": categories,
        "by_nature": sorted(by_nature.values(), key=lambda item: -(item["out_cents"] + item["in_cents"])),
        "top_merchants": merchants,
        "daily": [{"date": day, "expense_cents": amount} for day, amount in sorted(daily.items())],
        "monthly": [
            {
                "month": month,
                "expense_cents": value["expense_cents"],
                "refund_cents": value["refund_cents"],
                "other_refund_cents": value["other_refund_cents"],
            }
            for month, value in sorted(monthly.items())
        ],
        "refund_detail": refund_detail,
        "refund_note": (
            f"有 {totals['refund_unclear_count']} 笔退款（合计 "
            f"{totals['refund_unclear_cents'] / 100:.2f} 元）看不出退的是消费还是红包/转账，"
            "暂时没有抵扣消费，请到账单里把这几笔的性质改对。"
            if totals["refund_unclear_count"]
            else ""
        ),
        "completeness": completeness,
        "unmatched_refund_hint": unmatched_hint,
    }

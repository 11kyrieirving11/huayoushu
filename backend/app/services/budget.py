"""预算口径与购买影响计算（纯函数，不碰数据库）。

核心设计：**余额永不落库**。
每次计算都是「期初资金 − 基线之后的已确认支出 + 已匹配退款」重算一遍，因此：
- 删掉一笔记录，统计自动恢复（不需要任何补偿逻辑）；
- 同一笔重复提交被唯一键挡住，不会重复扣减；
- 用户改期初资金或基线日，只是换了一组参数，不存在"算乱账"的中间状态。

口径说明见 docs/资金口径说明.md，代码必须与那份文档一致。

口径 A（total，全额口径）
    用户在计划开始时填写该计划期的**生活费总额**。
    起算日 = 计划开始日，**包含开始日当天**的交易。

口径 B（remaining，月中余额口径）
    用户在月中某天填写**此刻手头还剩多少可用资金**。
    基线日之前的交易已经体现在这笔余额里，不能再扣一次。
    基线日**当天**分两种：保存余额之前就记的账（已含在余额里，不扣）和保存之后才买的东西（要扣）。
    区分办法是**录入序号** `plans.snapshot_tx_id`（保存那刻 MAX(transactions.id)），
    而不是秒级时间——同一秒内先记账、后填余额，用时间会判错（复测问题 2）。
    账单页还允许人工覆盖：`transactions.snapshot_excluded`（1 不扣 / 0 要扣 / NULL 自动）。

四个"钱"的概念（不要混用）：
- 可用资金 available = 期初 − 已确认支出 + 已匹配退款 + 已恢复的红包/转账退回
- 自由额度（全期）free_total = 期初 − Σ必要预算 − 储蓄 − 缓冲   （与花销无关）
- 预留剩余 reserved = Σmax(必要预算 − 该类已花, 0) + 储蓄 + 缓冲
- 自由额度（还剩）free_cents = available − reserved

退款要分成两类（2C 验收后补的口径）：
- **消费退款**：抵扣同类别支出，既还钱也降低该类"已花"，可以释放必要支出预留；
- **红包/转账退回**：钱确实回到手里，要计入可用资金；但它对应的支出本来就不算消费，
  所以**不能**去抵餐饮等消费分类，也**不能**释放必要支出预留。
  这类恢复单独记在 `totals.fund_restore_cents`，不混进 `refund_cents`（消费退款）。
两类都遵守同一条底线：只能用「退回日当天及之前、且本期确实扣过」的支出做额度，
累计恢复不能超过已扣金额；匹配不到的部分挂起，等用户核对，不自动猜。
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from ..money import format_cents
from . import platform as platform_mod

# 哪些性质的钱"退回来"时需要还给可用资金（它们对应的支出确实扣过钱，但不算消费）
RESTORABLE_NATURES = ("transfer", "redpacket")

FUND_RESTORE_LABEL = "红包 / 转账退回（恢复可用资金）"

DEDUCTION_RULE_TEXT: dict[str, str] = {
    "total": "全额口径：你填写的是本计划期的生活费总额，从计划开始日（含当天）起算，期间的支出从总额中扣减。",
    "remaining": "余额口径：你填写的是此刻手头剩余的可用资金，只扣减基线日之后、以及保存余额之后的记录，之前的账单不会重复扣减。",
}

INSUFFICIENT_INFO_TEXT = "信息不足"


# ---------------------------------------------------------------- 日期工具


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def add_days(value: str, days: int) -> str:
    return (_parse_date(value) + timedelta(days=days)).isoformat()


def _days_between(start: str, end: str) -> int:
    return (_parse_date(end) - _parse_date(start)).days


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _yuan(cents: int) -> str:
    """统一走分->元格式化，避免把「分」直接当「元」打印。"""
    return f"{format_cents(int(cents))} 元"


# ---------------------------------------------------------------- 口径窗口


def deduction_window(plan: dict[str, Any]) -> dict[str, Any]:
    """返回本计划期实际参与扣减的日期区间。

    empty=True 表示这个区间根本不存在（例如基线日 = 计划结束日且不含当天），
    此时**任何记录都不计入**，不能退化成"只有一天"。
    """
    baseline = plan["baseline_date"]
    lower = baseline if int(plan["include_baseline_day"]) else add_days(baseline, 1)
    upper = plan["end_date"]
    if upper < lower:
        return {"lower": lower, "upper": upper, "empty": True}
    return {"lower": lower, "upper": upper, "empty": False}


def _counts_as_new_expense(plan: dict[str, Any], tx: dict[str, Any], in_window: bool) -> bool:
    """这笔支出要不要从"当前余额"里扣。

    余额口径的难点：基线日当天可能既有"填余额之前就记的账"（已经体现在余额里，不能重复扣），
    也有"填完之后才买的东西"（必须扣）。秒级时间分不清同一秒内的先后，所以用**录入序号**：
    保存余额时记下那一刻账本里最大的交易 id（snapshot_tx_id），id 比它大的才是之后录入的新支出。

    账单页可以人工覆盖：`transaction_flags` 里针对"这份计划 + 这个快照"的判断，
    1 表示"已含在余额里，不扣"，0 表示"是余额之后的新支出，要扣"；
    没有判断（或判断属于旧快照）就按规则自动算。
    阶段 2B 之前的旧数据把判断记在 `transactions.snapshot_excluded` 上（不分计划），
    这里仍然兼容读取，但优先级低于按计划的判断。
    """
    override = tx.get("ownership_excluded")
    if override is None:
        override = tx.get("snapshot_excluded")
    if override is not None:
        return int(override) == 0
    if plan["mode"] != "remaining":
        return True
    if int(plan["include_baseline_day"]):
        return True
    if tx["trade_date"] != plan["baseline_date"]:
        return True
    if in_window:
        return True
    # 到这里说明：余额口径、不含当天、正好是基线日 → 只能靠快照分新旧
    snapshot_tx_id = plan.get("snapshot_tx_id")
    tx_id = tx.get("id")
    if snapshot_tx_id is not None and tx_id is not None:
        return int(tx_id) > int(snapshot_tx_id)
    # 老计划没有序号水位（升级前保存的）→ 退回比较微秒级时间
    snapshot_at = plan.get("snapshot_at")
    if snapshot_at and tx.get("created_at"):
        return str(tx["created_at"]) > str(snapshot_at)
    # 两样都没有：宁可少扣，也不重复扣历史账单
    return False


# ---------------------------------------------------------------- 预算计算


def compute_budget(
    plan: dict[str, Any] | None,
    necessary: list[dict[str, Any]],
    category_budgets: list[dict[str, Any]],
    transactions: list[dict[str, Any]],
    today: str,
) -> dict[str, Any]:
    """计算当前预算状态。输入都是数据库字典行，输出全部为整数分。"""
    if not plan:
        return {
            "has_plan": False,
            "needs_plan": True,
            "message": "还没有生效中的预算计划，先在「预算计划」里填写生活费和必要支出。",
        }

    window = deduction_window(plan)
    lower, upper, empty_window = window["lower"], window["upper"], window["empty"]
    opening = int(plan["opening_cents"])
    savings = int(plan["savings_goal_cents"])
    buffer_cents = int(plan["buffer_cents"])

    expense_by_cat: dict[str, int] = defaultdict(int)
    expense_count_by_cat: dict[str, int] = defaultdict(int)
    # 每个类别的支出明细 (交易日期, 金额)：退款只能用「退款日当天及之前」的支出做额度
    expense_dates_by_cat: dict[str, list[tuple[str, int]]] = defaultdict(list)
    # 非消费支出（发红包、转出）也会让钱变少，但不算消费。
    # 它们的退回要把钱还给可用资金，所以按性质单独记一份「已扣过的钱」。
    fund_expense_by_nature: dict[str, list[tuple[str, int]]] = defaultdict(list)
    fund_refunds_in_window: list[dict[str, Any]] = []
    expense_total = 0
    pending_expense = 0
    pending_count = 0
    ignored_failed = 0
    ignored_closed = 0
    ignored_transfer = 0
    ignored_income = 0
    ignored_refund_other = 0
    ignored_refund_unclear = 0
    refund_other_cents = 0
    refund_unclear_cents = 0
    counted = 0
    refunds_in_window: list[dict[str, Any]] = []

    plan_start = plan["start_date"]
    plan_end = plan["end_date"]

    for tx in transactions:
        trade_date = tx["trade_date"]
        # 1) 计划期之外一律不参与扣减（计划结束日的次天也不扣）
        if not (plan_start <= trade_date <= plan_end):
            continue
        # 2) 常规窗口；余额口径下基线日当天单独放行，再由录入序号/人工标记决定
        in_span = lower <= trade_date <= upper
        in_baseline_day = (
            plan["mode"] == "remaining"
            and not int(plan["include_baseline_day"])
            and trade_date == plan["baseline_date"]
        )
        if not (in_span or in_baseline_day):
            continue
        direction = tx["direction"]
        status = tx["status"]
        amount = int(tx["amount_cents"])

        if status != "success":
            if status == "pending" and direction == "expense":
                pending_expense += amount
                pending_count += 1
            elif status == "failed":
                ignored_failed += 1
            elif status == "closed":
                ignored_closed += 1
            continue

        if direction == "expense":
            if not _counts_as_new_expense(plan, tx, in_span):
                continue
            category = tx["category"]
            expense_total += amount
            expense_by_cat[category] += amount
            expense_count_by_cat[category] += 1
            expense_dates_by_cat[category].append((trade_date, amount))
            natural = (tx.get("nature") or "").strip()
            if natural in RESTORABLE_NATURES:
                fund_expense_by_nature[natural].append((trade_date, amount))
            counted += 1
        elif direction == "refund":
            # 退款分两种情况，别混在一起：
            # 1) 消费退款：抵扣同类别支出，同时把钱还回可用资金；
            # 2) 红包/转账退回：钱确实回来了，也要还回可用资金，
            #    但它不能抵扣餐饮等消费分类，也不能释放必要支出预留
            #    （否则会凭空多出"没花掉的吃饭钱"）。
            # 性质判断不出的退回不猜，挂起等用户确认。
            scope, _scope_basis = platform_mod.refund_scope_of_row(tx)
            if scope == "consumption":
                refunds_in_window.append(tx)
                counted += 1
            elif scope in RESTORABLE_NATURES:
                fund_refunds_in_window.append(tx)
                counted += 1
            else:
                if scope == "unknown":
                    ignored_refund_unclear += 1
                    refund_unclear_cents += amount
                else:
                    ignored_refund_other += 1
                    refund_other_cents += amount
                continue
        elif direction == "transfer":
            ignored_transfer += 1
        elif direction == "income":
            ignored_income += 1

    # ---- 退款匹配：按时间顺序，只允许用「退款日当天及之前」的同类别支出做额度。
    # 旧算法拿整期同类支出当额度，会让「先退款、后消费」的退款凭空匹配到未来支出（复测问题 3）。
    matched_refund_by_cat: dict[str, int] = defaultdict(int)
    refund_total = 0
    refund_unmatched_total = 0
    refund_unmatched: list[dict[str, Any]] = []
    for tx in sorted(refunds_in_window, key=lambda t: (t["trade_date"], t.get("id") or 0)):
        category = tx["category"]
        amount = int(tx["amount_cents"])
        spent_until_refund = sum(
            value for day, value in expense_dates_by_cat.get(category, []) if day <= tx["trade_date"]
        )
        capacity = spent_until_refund - matched_refund_by_cat.get(category, 0)
        if capacity > 0:
            matched = min(amount, capacity)
            matched_refund_by_cat[category] += matched
            refund_total += matched
            leftover = amount - matched
        else:
            matched = 0
            leftover = amount
        if leftover > 0:
            refund_unmatched_total += leftover
            refund_unmatched.append(
                {
                    "id": tx.get("id"),
                    "trade_date": tx["trade_date"],
                    "category": category,
                    "amount_cents": leftover,
                }
            )

    # ---- 非消费退回（红包 / 转账）：把钱还给可用资金，但**不进消费分类**。
    # 规则与消费退款一致：只能用「退回日当天及之前」、且本期确实扣过的同性质支出做额度，
    # 累计恢复不能超过那笔已扣金额；匹配不到的部分挂起，等用户核对归属，不猜。
    matched_fund_by_scope: dict[str, int] = defaultdict(int)
    fund_restore_total = 0
    fund_restore_rows: list[dict[str, Any]] = []
    fund_restore_unmatched_total = 0
    fund_restore_unmatched: list[dict[str, Any]] = []
    for tx in sorted(fund_refunds_in_window, key=lambda t: (t["trade_date"], t.get("id") or 0)):
        scope, scope_basis = platform_mod.refund_scope_of_row(tx)
        amount = int(tx["amount_cents"])
        spent_until_refund = sum(
            value for day, value in fund_expense_by_nature.get(scope, []) if day <= tx["trade_date"]
        )
        capacity = spent_until_refund - matched_fund_by_scope.get(scope, 0)
        matched = min(amount, capacity) if capacity > 0 else 0
        if matched > 0:
            matched_fund_by_scope[scope] += matched
            fund_restore_total += matched
            fund_restore_rows.append(
                {
                    "id": tx.get("id"),
                    "trade_date": tx["trade_date"],
                    "scope": scope,
                    "amount_cents": matched,
                    "basis": scope_basis,
                }
            )
        leftover = amount - matched
        if leftover > 0:
            fund_restore_unmatched_total += leftover
            fund_restore_unmatched.append(
                {
                    "id": tx.get("id"),
                    "trade_date": tx["trade_date"],
                    "scope": scope,
                    "amount_cents": leftover,
                    "reason": (
                        "这一期没有扣过对应性质的红包/转账支出"
                        if spent_until_refund == 0
                        else "可恢复额度已经用完（同一笔支出被多次退回）"
                    ),
                }
            )

    net_by_cat: dict[str, int] = {}
    for category in set(expense_by_cat) | set(matched_refund_by_cat):
        net_by_cat[category] = expense_by_cat.get(category, 0) - matched_refund_by_cat.get(category, 0)

    spent_total = expense_total - refund_total - fund_restore_total
    available = opening - spent_total

    # ---- 必要支出：用"尚未花掉"的部分做预留（见 docs/资金口径说明.md 第三节）
    necessary_sum = sum(int(item["amount_cents"]) for item in necessary)
    necessary_rows = []
    overspend: list[dict[str, Any]] = []
    necessary_spent = 0
    necessary_reserved = 0
    for item in necessary:
        category = item["category"]
        budget_cents = int(item["amount_cents"])
        used = max(0, net_by_cat.get(category, 0))
        remaining = budget_cents - used
        row = {
            "id": item.get("id"),
            "name": item["name"],
            "category": category,
            "amount_cents": budget_cents,
            "spent_cents": used,
            "remaining_cents": remaining,
            "reserved_cents": max(0, remaining),
            "is_necessary": True,
        }
        necessary_rows.append(row)
        necessary_spent += used
        necessary_reserved += max(0, remaining)
        if remaining < 0:
            overspend.append(
                {
                    "category": category,
                    "label": item["name"],
                    "kind": "necessary",
                    "budget_cents": budget_cents,
                    "spent_cents": used,
                    "gap_cents": -remaining,
                }
            )

    reserved_total = necessary_reserved + savings + buffer_cents
    free_total = opening - necessary_sum - savings - buffer_cents
    free = available - reserved_total

    allocated = sum(int(item["amount_cents"]) for item in category_budgets)
    unallocated = free_total - allocated

    category_rows = []
    for item in category_budgets:
        category = item["category"]
        budget_cents = int(item["amount_cents"])
        used = max(0, net_by_cat.get(category, 0))
        row = {
            "id": item.get("id"),
            "category": category,
            "amount_cents": budget_cents,
            "spent_cents": used,
            "remaining_cents": budget_cents - used,
            "is_necessary": False,
        }
        category_rows.append(row)
        if row["remaining_cents"] < 0:
            overspend.append(
                {
                    "category": category,
                    "label": category,
                    "kind": "budget",
                    "budget_cents": budget_cents,
                    "spent_cents": used,
                    "gap_cents": -row["remaining_cents"],
                }
            )

    budgeted_categories = {row["category"] for row in necessary_rows} | {
        row["category"] for row in category_rows
    }
    unbudgeted = [
        {"category": category, "spent_cents": amount}
        for category, amount in sorted(net_by_cat.items(), key=lambda kv: -kv[1])
        if category not in budgeted_categories and amount > 0
    ]
    unbudgeted_spent = sum(item["spent_cents"] for item in unbudgeted)
    unallocated_remaining = unallocated - unbudgeted_spent

    start_date = plan["start_date"]
    end_date = plan["end_date"]
    total_days = max(1, _days_between(start_date, end_date) + 1)
    if today > end_date:
        days_left = 0
    elif today < start_date:
        days_left = total_days
    else:
        days_left = _days_between(today, end_date) + 1

    focus = plan.get("focus_categories") or []
    if isinstance(focus, str):
        try:
            focus = json.loads(focus)
        except Exception:
            focus = []

    warnings: list[str] = []
    if empty_window:
        warnings.append(
            "基线日之后已经没有时间了：本期只会计入基线日当天、在保存余额之后录入的支出，"
            "其他日期（包括计划结束日的次天）都不会计入。"
        )
    if free_total < 0:
        warnings.append(
            f"必要支出、储蓄目标和缓冲合计 {_yuan(necessary_sum + savings + buffer_cents)}，"
            f"超过生活费总额 {_yuan(opening)}，缺口 {_yuan(-free_total)}。"
            "请调整其中一项，或补充生活费后再确认预算。"
        )
    if unallocated < 0:
        warnings.append(
            f"分类预算合计比自由额度多 {_yuan(-unallocated)}，请减少某一类的预算。"
        )
    for item in overspend:
        warnings.append(
            f"「{item['label']}」已超出 {_yuan(item['gap_cents'])}"
            f"（预算 {_yuan(item['budget_cents'])}，已用 {_yuan(item['spent_cents'])}）。"
        )
    if refund_unmatched_total > 0:
        warnings.append(
            f"有 {len(refund_unmatched)} 笔退款没有匹配到本期同类别支出，共 {_yuan(refund_unmatched_total)}，"
            "未计入可用资金。如果这笔退款确实应算进本期，请补录对应支出，或重新填写当前余额。"
        )
    if fund_restore_unmatched_total > 0:
        warnings.append(
            f"有 {len(fund_restore_unmatched)} 笔红包/转账退回找不到本期已经扣过的对应支出，"
            f"共 {_yuan(fund_restore_unmatched_total)}，没有自动恢复资金。"
            "请到账单记录里核对归属（比如原支出是否在基线日之前、是否被标成「已含在余额里」）。"
        )
    if refund_other_cents > 0:
        warnings.append(
            f"有 {ignored_refund_other} 笔退回的性质是「提现/充值」这类内部流转，共 {_yuan(refund_other_cents)}，"
            "没有计入可用资金。如果其中其实有该退回的钱，请到账单记录里改一下性质。"
        )
    if refund_unclear_cents > 0:
        warnings.append(
            f"有 {ignored_refund_unclear} 笔退款还没确认性质，共 {_yuan(refund_unclear_cents)}，"
            "暂时没有计入可用资金。请到账单记录里把性质改成「消费退款」或「红包/转账退回」。"
        )

    return {
        "has_plan": True,
        "needs_plan": False,
        "plan": {
            "id": plan["id"],
            "mode": plan["mode"],
            "mode_label": "全额口径" if plan["mode"] == "total" else "余额口径",
            "start_date": start_date,
            "end_date": end_date,
            "baseline_date": plan["baseline_date"],
            "include_baseline_day": bool(int(plan["include_baseline_day"])),
            "snapshot_at": plan.get("snapshot_at"),
            "snapshot_tx_id": plan.get("snapshot_tx_id"),
            "opening_cents": opening,
            "savings_goal_cents": savings,
            "buffer_cents": buffer_cents,
            "focus_categories": focus,
            "is_demo": bool(int(plan.get("is_demo") or 0)),
            "rule_text": DEDUCTION_RULE_TEXT.get(plan["mode"], ""),
        },
        "window": {"lower": lower, "upper": upper, "empty": empty_window},
        "totals": {
            "expense_cents": expense_total,
            "refund_cents": refund_total,
            "refund_unmatched_cents": refund_unmatched_total,
            "refund_unmatched_count": len(refund_unmatched),
            "refund_unmatched": refund_unmatched,
            # 红包 / 转账退回：钱回到可用资金，但不算消费退款（口径见本文件顶部与 docs）
            "fund_restore_cents": fund_restore_total,
            "fund_restore_count": len(fund_restore_rows),
            "fund_restore_label": FUND_RESTORE_LABEL,
            "fund_restore": fund_restore_rows,
            "fund_restore_unmatched_cents": fund_restore_unmatched_total,
            "fund_restore_unmatched_count": len(fund_restore_unmatched),
            "fund_restore_unmatched": fund_restore_unmatched,
            "refund_other_cents": refund_other_cents,
            "refund_unclear_cents": refund_unclear_cents,
            "spent_cents": spent_total,
            "available_cents": available,
            "pending_expense_cents": pending_expense,
            "pending_count": pending_count,
            "counted_transactions": counted,
            "ignored": {
                "failed": ignored_failed,
                "closed": ignored_closed,
                "transfer": ignored_transfer,
                "income": ignored_income,
                # 提现/充值这类内部流转的"退回"：不恢复资金（钱只是在自己的账户之间挪）
                "refund_other": ignored_refund_other,
                # 性质待确认的退款：不抵扣、也不恢复，等用户改性质
                "refund_unclear": ignored_refund_unclear,
            },
        },
        "allocation": {
            "necessary_cents": necessary_sum,
            "necessary_spent_cents": necessary_spent,
            "necessary_reserved_cents": necessary_reserved,
            "savings_cents": savings,
            "buffer_cents": buffer_cents,
            "reserved_cents": reserved_total,
            "free_total_cents": free_total,
            "free_cents": free,
            "allocated_cents": allocated,
            "unallocated_cents": unallocated,
            "unallocated_remaining_cents": unallocated_remaining,
            "unbudgeted_spent_cents": unbudgeted_spent,
        },
        "necessary": necessary_rows,
        "categories": category_rows,
        "unbudgeted": unbudgeted,
        "overspend": overspend,
        "period": {
            "total_days": total_days,
            "days_left": days_left,
            "today": today,
            "avg_daily_free_cents": (free // days_left) if free > 0 and days_left > 0 else None,
        },
        "warnings": warnings,
        "by_category": [
            {"category": category, "spent_cents": amount}
            for category, amount in sorted(net_by_cat.items(), key=lambda kv: -kv[1])
            if amount > 0
        ],
    }


# ---------------------------------------------------------------- 购买影响


def _push(impacts: list[dict[str, Any]], kind: str, title: str, detail: str, amount_cents: int | None = None):
    item: dict[str, Any] = {"kind": kind, "title": title, "detail": detail}
    if amount_cents is not None:
        item["amount_cents"] = amount_cents
    impacts.append(item)


def analyze_purchase(
    budget: dict[str, Any],
    plan: dict[str, Any] | None,
    necessary: list[dict[str, Any]],
    category_budgets: list[dict[str, Any]],
    item: dict[str, Any],
    transactions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """判断这笔购买对预算/必要支出/储蓄目标/缓冲的影响。

    只做计算与规则说明，不写库；前端展示的是"预览"。

    传入 transactions 时，会构造一笔"假设已买"的记录，再用同一个 compute_budget
    重算一遍（保证预览结果与真实记账完全一致）；不传时退化为等价的算术推算。
    """
    price = int(item["price_cents"])
    category = item["category"]
    purpose = (item.get("purpose") or "").strip()
    urgency = (item.get("urgency") or "").strip()
    has_alt = bool(item.get("has_alternative"))

    if not budget.get("has_plan"):
        return {
            "ok": False,
            "reason": "no_plan",
            "message": "还没有预算计划，先填写生活费和必要支出，才能计算这笔购买的影响。",
        }

    totals = budget["totals"]
    allocation = budget["allocation"]
    today = budget["period"]["today"]
    available = totals["available_cents"]
    free = allocation["free_cents"]
    reserved_total = allocation["reserved_cents"]

    planned_date = (item.get("planned_date") or "").strip() or today
    outside_plan = planned_date < plan["start_date"] or planned_date > plan["end_date"]

    necessary_row = next((row for row in budget["necessary"] if row["category"] == category), None)
    category_row = next((row for row in budget["categories"] if row["category"] == category), None)
    if necessary_row:
        category_kind = "necessary"
        category_budget = necessary_row["amount_cents"]
        category_remaining = necessary_row["remaining_cents"]
    elif category_row:
        category_kind = "budget"
        category_budget = category_row["amount_cents"]
        category_remaining = category_row["remaining_cents"]
    else:
        category_kind = "unbudgeted"
        category_budget = None
        category_remaining = None

    after: dict[str, Any] | None = None
    if transactions is not None and not outside_plan:
        synthetic = {
            "id": -1,
            "trade_date": planned_date,
            "amount_cents": price,
            "direction": "expense",
            "status": "success",
            "category": category,
            "merchant": item.get("name") or "（购买分析预览）",
            "created_at": _now_iso(),
            # 这是"假设现在买"的新支出：不能让它被余额快照的序号规则判成旧账
            "snapshot_excluded": 0,
        }
        after = compute_budget(
            plan, necessary, category_budgets, list(transactions) + [synthetic], today
        )

    if after is not None:
        available_after = after["totals"]["available_cents"]
        free_after = after["allocation"]["free_cents"]
        reserved_after = after["allocation"]["reserved_cents"]
        if category_kind == "necessary":
            row = next((r for r in after["necessary"] if r["category"] == category), None)
            category_remaining_after = row["remaining_cents"] if row else None
        elif category_kind == "budget":
            row = next((r for r in after["categories"] if r["category"] == category), None)
            category_remaining_after = row["remaining_cents"] if row else None
        else:
            category_remaining_after = None
    else:
        # 算术退化路径：与 compute_budget 的口径等价
        available_after = available - price
        if category_kind == "necessary" and category_remaining is not None:
            category_remaining_after = category_remaining - price
            free_after = free - max(0, price - max(category_remaining, 0))
            reserved_after = reserved_total - min(price, max(category_remaining, 0))
        else:
            category_remaining_after = (
                None if category_remaining is None else category_remaining - price
            )
            free_after = free - price
            reserved_after = reserved_total

    budget_gap = 0
    if category_remaining_after is not None and category_remaining_after < 0:
        budget_gap = -category_remaining_after

    impacts: list[dict[str, Any]] = []
    if outside_plan:
        _push(
            impacts,
            "period",
            "不在当前计划期",
            f"这笔打算在 {planned_date} 买，可当前计划是 {plan['start_date']} 到 {plan['end_date']}，"
            "所以它不会计入这一期的预算。要按这一期算，请把预计购买日期改到计划期内。",
            price,
        )
    _push(
        impacts,
        "available",
        "可用资金",
        f"从 {_yuan(available)} 变为 {_yuan(available_after)}。",
        available_after,
    )
    _push(
        impacts,
        "free",
        "自由额度",
        f"扣除必要支出剩余、储蓄与缓冲后，可自由安排的钱从 {_yuan(free)} 变为 {_yuan(free_after)}。",
        free_after,
    )
    if category_kind != "unbudgeted":
        label = "必要支出" if category_kind == "necessary" else "分类预算"
        _push(
            impacts,
            "category",
            f"{label} · {category}",
            f"预算 {_yuan(category_budget)}，已用 {_yuan(category_budget - (category_remaining or 0))}；"
            f"买完后这一类剩余 {_yuan(category_remaining_after or 0)}。",
            category_remaining_after,
        )
    else:
        _push(
            impacts,
            "category",
            f"类别 · {category}",
            "这一类别还没有设置预算上限，所以这笔钱直接从自由额度里出。",
            None,
        )

    if free_after < 0:
        need = -free_after
        _push(
            impacts,
            "reserved",
            "会占用预留资金",
            f"自由额度不够，需要动用预留的 {_yuan(need)}。"
            f"按先缓冲后储蓄的顺序，会先用缓冲 {_yuan(min(need, allocation['buffer_cents']))}。",
            need,
        )
    if available_after < 0:
        _push(
            impacts,
            "deficit",
            "资金不足",
            f"这笔钱比当前可用的 {_yuan(available)} 多 {_yuan(-available_after)}。",
            -available_after,
        )
    if has_alt:
        _push(
            impacts,
            "alternative",
            "你提到已有替代品",
            "如果现有物品还能满足用途，可以先把这笔钱留着。这只是提醒，不是结论。",
            None,
        )
    focus = budget["plan"].get("focus_categories") or []
    focus_hit = category in focus
    if focus_hit:
        _push(
            impacts,
            "focus",
            "这是你希望控制的类别",
            f"「{category}」被你标记为本月重点控制的类别，买之前值得再想一下。",
            None,
        )

    missing: list[str] = []
    if not purpose:
        missing.append("这笔钱主要解决什么问题？（例如：上课记笔记、跑步听歌）")
    if not urgency:
        missing.append("你大概什么时候必须用到它？（近期必须用 / 早晚要买 / 只是想看看）")
    if outside_plan:
        missing.append("预计购买日期不在当前计划期内，要先决定它算哪一期，结论才有意义。")
    if budget_gap > 0:
        missing.append(
            f"「{category}」这一类会超出 {_yuan(budget_gap)}，你打算从哪一类挪？还是推迟到下个计划期？"
        )

    can_advise = bool(purpose)

    if outside_plan:
        verdict = "insufficient"
        verdict_label = "不在当前计划期"
    elif available_after < 0:
        verdict = "insufficient"
        verdict_label = "比可用资金多"
    elif free_after < 0:
        verdict = "risk"
        verdict_label = "会动用预留资金"
    elif budget_gap > 0:
        verdict = "tight"
        verdict_label = "会让某一类超出预算"
    elif not can_advise:
        verdict = "insufficient"
        verdict_label = INSUFFICIENT_INFO_TEXT
    else:
        verdict = "ok"
        verdict_label = "在计划内"

    advice: list[str] = []
    if can_advise and not outside_plan:
        if verdict == "ok":
            advice.append(
                f"买下它以后，本月还能自由安排 {_yuan(free_after)}；"
                f"按计划还剩 {budget['period']['days_left']} 天，平均每天约 "
                f"{_yuan(max(free_after, 0) // max(budget['period']['days_left'], 1))}。"
            )
            if category_kind != "unbudgeted":
                advice.append(
                    f"它落在「{category}」这一类里，买完这一类还剩 {_yuan(category_remaining_after or 0)}，"
                    "不影响你预留的必要支出和储蓄目标。"
                )
            else:
                advice.append(f"「{category}」没有单独设预算，这笔钱从自由额度里出，仍在你计划的范围内。")
        if verdict == "tight":
            advice.append(
                f"这笔 {_yuan(price)} 的支出会让「{category}」超出预算 {_yuan(budget_gap)}，"
                "但不会动用必要支出和储蓄。可以考虑减少同类的其他支出，或把这笔放到下个计划期。"
            )
        if verdict == "risk":
            advice.append(
                f"买完之后自由额度是负的 {_yuan(-free_after)}，意味着会用到你预留的缓冲或储蓄。"
                f"如果这笔确实需要，可以在预算页把 {_yuan(reserved_total)} 的预留重新分配；"
                "如果不着急，放到下个计划期压力会小一些。"
            )
        if verdict == "insufficient" and available_after < 0:
            advice.append(
                f"目前可用资金是 {_yuan(available)}，差 {_yuan(-available_after)}。"
                "这不代表不能买，但需要你先决定钱从哪来（等下笔生活费、减少其他支出，或调整目标）。"
            )
        if has_alt and verdict != "ok":
            advice.append("你提到已经有替代品，先用现有物品顶一段时间，也是完全合理的安排。")
        if focus_hit:
            advice.append(f"「{category}」是你本月想控制的类别，这次的金额值得记一笔，方便月底回看。")
    elif outside_plan:
        advice.append(
            f"这笔 {_yuan(price)} 的支出目前算不进 {plan['start_date']} 到 {plan['end_date']} 这一期。"
            "如果它确实会在这一期发生，请把预计购买日期改到计划期内再看一次。"
        )
    else:
        advice.append("先补充一下用途，我才能说得更具体；现在只能算出钱数上的变化。")

    return {
        "ok": True,
        "verdict": verdict,
        "verdict_label": verdict_label,
        "outside_plan": outside_plan,
        "planned_date": planned_date,
        "price_cents": price,
        "category": category,
        "category_kind": category_kind,
        "available_before_cents": available,
        "available_after_cents": available_after,
        "free_before_cents": free,
        "free_after_cents": free_after,
        "free_total_cents": allocation["free_total_cents"],
        "reserved_cents": reserved_total,
        "reserved_after_cents": reserved_after,
        "category_budget_cents": category_budget,
        "category_remaining_before_cents": category_remaining,
        "category_remaining_after_cents": category_remaining_after,
        "budget_gap_cents": budget_gap,
        "impacts": impacts,
        "missing_info": missing,
        "can_advise": can_advise,
        "advice": advice,
        "advice_source": "rule",  # 阶段 1 由程序规则生成；阶段 3 换成模型解释
        "focus_hit": focus_hit,
        "plan_id": plan["id"] if plan else None,
        "today": today,
    }

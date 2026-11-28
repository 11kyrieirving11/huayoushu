"""预算口径测试 —— 重点是"月中余额口径"不会把历史账单再扣一次。"""

from __future__ import annotations

from app.services.budget import compute_budget, deduction_window

from conftest import make_plan, make_tx

TODAY = "2025-09-20"


def test_total_mode_includes_baseline_day():
    plan = make_plan(mode="total", baseline_date="2025-09-01", include_baseline_day=1)
    transactions = [
        make_tx("2025-09-01", 1000),
        make_tx("2025-08-31", 5000),
        make_tx("2025-09-10", 500, direction="refund"),
    ]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["window"] == {"lower": "2025-09-01", "upper": "2025-09-30", "empty": False}
    assert result["totals"]["expense_cents"] == 1000
    assert result["totals"]["refund_cents"] == 500
    assert result["totals"]["spent_cents"] == 500
    assert result["totals"]["available_cents"] == 250000 - 500


def test_remaining_mode_skips_baseline_day():
    """月中口径：基线日当天及之前的花销已经体现在"手头余额"里，不能重复扣。"""
    plan = make_plan(
        mode="remaining",
        baseline_date="2025-09-15",
        include_baseline_day=0,
        opening_cents=120000,
    )
    transactions = [
        make_tx("2025-09-10", 9000),   # 基线日之前：已体现在余额里，不扣
        make_tx("2025-09-15", 8000),   # 基线日当天：不扣（当天支出多半已记入余额）
        make_tx("2025-09-16", 3000),   # 基线日之后：扣
    ]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["window"] == {"lower": "2025-09-16", "upper": "2025-09-30", "empty": False}
    assert result["totals"]["spent_cents"] == 3000
    assert result["totals"]["available_cents"] == 117000


def test_remaining_mode_with_baseline_day_included_deducts_one_more():
    plan = make_plan(
        mode="remaining",
        baseline_date="2025-09-15",
        include_baseline_day=1,
        opening_cents=120000,
    )
    transactions = [make_tx("2025-09-15", 8000), make_tx("2025-09-16", 3000)]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["totals"]["spent_cents"] == 11000
    assert result["totals"]["available_cents"] == 109000


def test_income_transfer_failed_closed_pending_are_excluded():
    plan = make_plan()
    transactions = [
        make_tx("2025-09-02", 2000),
        make_tx("2025-09-02", 5000, direction="income"),
        make_tx("2025-09-03", 3000, direction="transfer"),
        make_tx("2025-09-04", 4000, status="failed"),
        make_tx("2025-09-05", 4500, status="closed"),
        make_tx("2025-09-06", 6000, status="pending"),
    ]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["totals"]["expense_cents"] == 2000
    assert result["totals"]["spent_cents"] == 2000
    assert result["totals"]["pending_expense_cents"] == 6000
    assert result["totals"]["pending_count"] == 1
    assert result["totals"]["ignored"] == {
        "failed": 1,
        "closed": 1,
        "transfer": 1,
        "income": 1,
        # 2C 之后退款按"退的是不是消费"分开数：红包/转账退回、性质待确认的退款
        # 都不抵扣可用资金，但也要能被看见，所以单独计数（这里都没有，所以是 0）
        "refund_other": 0,
        "refund_unclear": 0,
    }
    assert result["totals"]["counted_transactions"] == 1


def test_budget_equation_holds():
    plan = make_plan(opening_cents=250000, savings_goal_cents=20000, buffer_cents=10000)
    necessary = [
        {"id": 1, "name": "吃饭", "category": "餐饮", "amount_cents": 90000},
        {"id": 2, "name": "交通", "category": "交通", "amount_cents": 15000},
    ]
    budgets = [{"id": 1, "category": "娱乐社交", "amount_cents": 20000}]
    transactions = [make_tx("2025-09-05", 30000, category="餐饮")]
    result = compute_budget(plan, necessary, budgets, transactions, TODAY)

    totals = result["totals"]
    allocation = result["allocation"]
    assert totals["available_cents"] == 220000
    assert allocation["necessary_cents"] == 105000
    # 必要支出餐费已花 300 元，只剩 600 元需要预留（不再按总额 1050 元重复占用）
    assert allocation["necessary_reserved_cents"] == 75000
    assert allocation["reserved_cents"] == 75000 + 20000 + 10000
    assert allocation["free_cents"] == 220000 - 105000
    assert allocation["free_total_cents"] == 250000 - 105000 - 20000 - 10000
    assert allocation["allocated_cents"] == 20000
    assert allocation["unallocated_cents"] == allocation["free_total_cents"] - 20000
    # 等式①：期初 = 必要预算 + 储蓄 + 缓冲 + 全期自由额度
    assert (
        allocation["necessary_cents"]
        + allocation["savings_cents"]
        + allocation["buffer_cents"]
        + allocation["free_total_cents"]
        == plan["opening_cents"]
    )
    # 等式②：可用资金 = 尚未花掉的预留 + 剩余自由额度
    assert allocation["reserved_cents"] + allocation["free_cents"] == totals["available_cents"]
    # 必要支出用掉 300 元，剩 600 元
    assert result["necessary"][0]["spent_cents"] == 30000
    assert result["necessary"][0]["remaining_cents"] == 60000


def test_paid_necessary_expense_releases_reserve():
    """测试报告问题 2：已花掉的必要支出不能再继续占着预留。"""
    plan = make_plan(opening_cents=200000)
    necessary = [{"id": 1, "name": "吃饭", "category": "餐饮", "amount_cents": 100000}]
    transactions = [make_tx("2025-09-05", 20000, category="餐饮")]
    result = compute_budget(plan, necessary, [], transactions, TODAY)

    assert result["totals"]["available_cents"] == 180000
    assert result["allocation"]["reserved_cents"] == 80000
    assert result["allocation"]["free_cents"] == 100000
    assert result["allocation"]["free_total_cents"] == 100000


def test_necessary_overspend_is_reported_not_hidden():
    plan = make_plan(opening_cents=250000)
    necessary = [{"id": 1, "name": "吃饭", "category": "餐饮", "amount_cents": 90000}]
    transactions = [make_tx("2025-09-05", 95000, category="餐饮")]
    result = compute_budget(plan, necessary, [], transactions, TODAY)
    assert result["overspend"][0]["gap_cents"] == 5000
    assert result["necessary"][0]["remaining_cents"] == -5000
    assert any("超出" in text for text in result["warnings"])


def test_negative_free_amount_shows_gap():
    plan = make_plan(opening_cents=100000)
    necessary = [{"id": 1, "name": "吃饭", "category": "餐饮", "amount_cents": 90000}]
    result = compute_budget(plan, necessary, [], [], TODAY)
    assert result["allocation"]["free_cents"] == 10000

    plan2 = make_plan(opening_cents=50000)
    result2 = compute_budget(plan2, necessary, [], [], TODAY)
    assert result2["allocation"]["free_cents"] == -40000
    assert any("缺口" in text for text in result2["warnings"])


def test_refund_reduces_same_category():
    plan = make_plan()
    necessary = [{"id": 1, "name": "吃饭", "category": "餐饮", "amount_cents": 90000}]
    transactions = [
        make_tx("2025-09-05", 20000, category="餐饮"),
        make_tx("2025-09-06", 5000, category="餐饮", direction="refund"),
    ]
    result = compute_budget(plan, necessary, [], transactions, TODAY)
    assert result["necessary"][0]["spent_cents"] == 15000
    assert result["necessary"][0]["remaining_cents"] == 75000


def test_unbudgeted_category_is_listed():
    plan = make_plan()
    necessary = [{"id": 1, "name": "吃饭", "category": "餐饮", "amount_cents": 90000}]
    transactions = [make_tx("2025-09-05", 6000, category="医疗")]
    result = compute_budget(plan, necessary, [], transactions, TODAY)
    assert result["unbudgeted"] == [{"category": "医疗", "spent_cents": 6000}]


def test_no_plan_returns_empty_state():
    result = compute_budget(None, [], [], [], TODAY)
    assert result["has_plan"] is False
    assert result["needs_plan"] is True


def test_days_left_counts_today():
    plan = make_plan()
    result = compute_budget(plan, [], [], [], "2025-09-28")
    assert result["period"]["days_left"] == 3
    assert result["period"]["total_days"] == 30

    expired = compute_budget(plan, [], [], [], "2025-10-05")
    assert expired["period"]["days_left"] == 0


def test_window_never_inverted_when_baseline_after_end():
    plan = make_plan(baseline_date="2025-09-30", include_baseline_day=0, end_date="2025-09-30")
    window = deduction_window(plan)
    assert window["empty"] is True
    assert window["lower"] > window["upper"]


def test_empty_window_deducts_nothing():
    """测试报告问题 7：空窗口不能退化成"只有一天"，否则会凭空扣钱。"""
    plan = make_plan(
        mode="remaining",
        baseline_date="2025-09-30",
        include_baseline_day=0,
        end_date="2025-09-30",
        opening_cents=200000,
    )
    transactions = [make_tx("2025-10-01", 10000), make_tx("2025-10-02", 5000, status="pending")]
    result = compute_budget(plan, [], [], transactions, "2025-09-30")
    assert result["window"]["empty"] is True
    assert result["totals"]["expense_cents"] == 0
    assert result["totals"]["pending_expense_cents"] == 0
    assert result["totals"]["available_cents"] == 200000
    # 空窗口不再等于"一笔都不扣"：基线日当天快照后的新支出仍要扣，所以提示文案改了（复测问题 1）
    assert any("基线日当天" in text for text in result["warnings"])


def test_remaining_mode_counts_new_same_day_record_after_snapshot():
    """测试报告问题 1：今天填余额、今天买东西，要扣。"""
    plan = make_plan(
        mode="remaining",
        baseline_date="2025-09-15",
        include_baseline_day=0,
        opening_cents=80000,
        snapshot_at="2025-09-15T10:00:00",
    )
    transactions = [
        make_tx("2025-09-15", 5000, created_at="2025-09-15T09:00:00"),  # 填余额之前记的：已体现在余额里
        make_tx("2025-09-15", 10000, created_at="2025-09-15T11:00:00"),  # 填余额之后买的：要扣
        make_tx("2025-09-16", 2000, created_at="2025-09-16T09:00:00"),
    ]
    result = compute_budget(plan, [], [], transactions, "2025-09-15")
    assert result["totals"]["expense_cents"] == 12000
    assert result["totals"]["available_cents"] == 80000 - 12000


def test_remaining_mode_without_snapshot_keeps_old_behaviour():
    """旧数据没有快照时间：保留"基线日当天不扣"的旧行为，宁可少扣不可重复扣。"""
    plan = make_plan(
        mode="remaining",
        baseline_date="2025-09-15",
        include_baseline_day=0,
        opening_cents=80000,
    )
    transactions = [make_tx("2025-09-15", 10000, created_at="2025-09-15T11:00:00")]
    result = compute_budget(plan, [], [], transactions, "2025-09-15")
    assert result["totals"]["available_cents"] == 80000


def test_unmatched_refund_is_not_counted():
    """测试报告问题 8：没有对应支出的退款不能直接给预算加钱。"""
    plan = make_plan(opening_cents=200000)
    transactions = [make_tx("2025-09-10", 50000, direction="refund", category="日用")]
    result = compute_budget(plan, [], [], transactions, TODAY)

    assert result["totals"]["refund_cents"] == 0
    assert result["totals"]["refund_unmatched_cents"] == 50000
    assert result["totals"]["refund_unmatched_count"] == 1
    assert result["totals"]["available_cents"] == 200000
    assert any("退款" in text for text in result["warnings"])


def test_matched_refund_needs_earlier_same_category_expense():
    plan = make_plan(opening_cents=200000)
    transactions = [
        make_tx("2025-09-12", 30000, category="日用"),
        make_tx("2025-09-15", 30000, category="日用", direction="refund"),
    ]
    matched = compute_budget(plan, [], [], transactions, TODAY)
    assert matched["totals"]["refund_cents"] == 30000
    assert matched["totals"]["available_cents"] == 200000

    # 退款日期早于同类别支出：原支出不在这一期，退款也不计入
    refund_first = compute_budget(
        plan,
        [],
        [],
        [
            make_tx("2025-09-05", 30000, category="日用", direction="refund"),
            make_tx("2025-09-12", 30000, category="日用"),
        ],
        TODAY,
    )
    assert refund_first["totals"]["refund_cents"] == 0
    assert refund_first["totals"]["refund_unmatched_cents"] == 30000


def test_refund_cannot_exceed_same_category_expense():
    plan = make_plan(opening_cents=200000)
    transactions = [
        make_tx("2025-09-05", 10000, category="日用"),
        make_tx("2025-09-06", 15000, category="日用", direction="refund"),
    ]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["totals"]["refund_cents"] == 10000
    assert result["totals"]["refund_unmatched_cents"] == 5000
    assert result["totals"]["available_cents"] == 200000


# ---------------------------------------------------------------- 复测问题 1
# 基日 = 计划结束日 = 今天，余额口径且不含当天 → 常规窗口为空。
# 快照之后新买的仍要扣，计划期外的一分不扣。


def _last_day_plan(**overrides):
    defaults = dict(
        mode="remaining",
        start_date="2025-09-01",
        end_date="2025-09-20",
        baseline_date="2025-09-20",
        include_baseline_day=0,
        opening_cents=80000,
        savings_goal_cents=0,
        buffer_cents=0,
    )
    defaults.update(overrides)
    return make_plan(**defaults)


def test_last_day_purchase_after_snapshot_is_counted():
    plan = _last_day_plan(snapshot_tx_id=5)
    # 快照之后才录入（id 6）→ 属于新支出，要扣
    transactions = [make_tx("2025-09-20", 10000, id=6)]
    result = compute_budget(plan, [], [], transactions, "2025-09-20")
    assert result["window"]["empty"] is True
    assert result["totals"]["expense_cents"] == 10000
    assert result["totals"]["available_cents"] == 70000


def test_last_day_expense_before_snapshot_is_still_excluded():
    plan = _last_day_plan(snapshot_tx_id=5)
    # 快照之前就在账本里（id 3）→ 已含在余额里，不扣
    transactions = [make_tx("2025-09-20", 5000, id=3)]
    result = compute_budget(plan, [], [], transactions, "2025-09-20")
    assert result["totals"]["expense_cents"] == 0
    assert result["totals"]["available_cents"] == 80000


def test_next_day_after_plan_is_still_ignored():
    plan = _last_day_plan(snapshot_tx_id=5)
    transactions = [make_tx("2025-09-21", 10000, id=9)]
    result = compute_budget(plan, [], [], transactions, "2025-09-21")
    assert result["totals"]["expense_cents"] == 0
    assert result["totals"]["available_cents"] == 80000


# ---------------------------------------------------------------- 复测问题 2
# 同一秒内先记账、后填余额：靠录入序号（快照水位）区分，不能靠秒级时间。


def test_same_second_expense_before_snapshot_not_counted():
    plan = _last_day_plan(snapshot_tx_id=7, snapshot_at="2025-09-20T15:09:45.000123")
    transactions = [
        make_tx("2025-09-20", 5000, id=7, created_at="2025-09-20T15:09:45.000120"),
    ]
    result = compute_budget(plan, [], [], transactions, "2025-09-20")
    assert result["totals"]["expense_cents"] == 0
    assert result["totals"]["available_cents"] == 80000


def test_new_expense_after_snapshot_same_second_is_counted():
    plan = _last_day_plan(snapshot_tx_id=7, snapshot_at="2025-09-20T15:09:45.000123")
    transactions = [
        make_tx("2025-09-20", 5000, id=7, created_at="2025-09-20T15:09:45.000120"),
        make_tx("2025-09-20", 10000, id=8, created_at="2025-09-20T15:09:45.000456"),
    ]
    result = compute_budget(plan, [], [], transactions, "2025-09-20")
    assert result["totals"]["expense_cents"] == 10000
    assert result["totals"]["available_cents"] == 70000


def test_microsecond_snapshot_separates_records():
    """没有序号（老计划）时退回比较微秒级 created_at。"""
    plan = _last_day_plan(snapshot_tx_id=None, snapshot_at="2025-09-20T15:09:45.000300")
    transactions = [
        make_tx("2025-09-20", 5000, id=1, created_at="2025-09-20T15:09:45.000120"),
        make_tx("2025-09-20", 10000, id=2, created_at="2025-09-20T15:09:45.000400"),
    ]
    result = compute_budget(plan, [], [], transactions, "2025-09-20")
    assert result["totals"]["expense_cents"] == 10000


def test_manual_override_wins_over_snapshot_order():
    plan = _last_day_plan(snapshot_tx_id=5)
    transactions = [
        # id 更小（快照之前），但用户说"这笔是余额之后的新支出"
        make_tx("2025-09-20", 4000, id=3, snapshot_excluded=0),
        # id 更大（快照之后），但用户说"这笔已经含在余额里"
        make_tx("2025-09-20", 9000, id=8, snapshot_excluded=1),
    ]
    result = compute_budget(plan, [], [], transactions, "2025-09-20")
    assert result["totals"]["expense_cents"] == 4000
    assert result["totals"]["available_cents"] == 76000


# ---------------------------------------------------------------- 复测问题 3
# 退款只能用到"退款日当天及之前"的同类别支出做额度。


def test_refund_cannot_use_later_expense():
    plan = make_plan(opening_cents=200000)
    transactions = [
        make_tx("2025-09-01", 10000, category="餐饮", id=1),
        make_tx("2025-09-02", 50000, category="餐饮", direction="refund", id=2),
        make_tx("2025-09-03", 100000, category="餐饮", id=3),
    ]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["totals"]["refund_cents"] == 10000
    assert result["totals"]["refund_unmatched_cents"] == 40000
    assert result["totals"]["expense_cents"] == 110000
    assert result["totals"]["available_cents"] == 100000


def test_multiple_partial_refunds_share_one_quota():
    plan = make_plan(opening_cents=200000)
    transactions = [
        make_tx("2025-09-01", 10000, category="餐饮", id=1),
        make_tx("2025-09-05", 4000, category="餐饮", direction="refund", id=2),
        make_tx("2025-09-06", 4000, category="餐饮", direction="refund", id=3),
        make_tx("2025-09-07", 4000, category="餐饮", direction="refund", id=4),
    ]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["totals"]["refund_cents"] == 10000
    assert result["totals"]["refund_unmatched_cents"] == 2000
    assert result["totals"]["available_cents"] == 200000


def test_refund_quota_grows_with_expense_on_same_day():
    plan = make_plan(opening_cents=200000)
    transactions = [
        make_tx("2025-09-05", 8000, category="餐饮", id=1),
        make_tx("2025-09-05", 5000, category="餐饮", direction="refund", id=2),
    ]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["totals"]["refund_cents"] == 5000
    assert result["totals"]["refund_unmatched_cents"] == 0
    assert result["totals"]["available_cents"] == 197000


def test_refund_out_of_plan_period_is_ignored():
    plan = make_plan(opening_cents=200000)
    transactions = [
        make_tx("2025-09-05", 10000, category="餐饮", id=1),
        make_tx("2025-10-02", 5000, category="餐饮", direction="refund", id=2),
    ]
    result = compute_budget(plan, [], [], transactions, TODAY)
    assert result["totals"]["refund_cents"] == 0
    assert result["totals"]["refund_unmatched_cents"] == 0
    assert result["totals"]["available_cents"] == 190000

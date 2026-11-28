"""购买影响分析测试：金额变化 + 语气与"不自信结论"的边界。"""

from __future__ import annotations

from app.services.budget import analyze_purchase, compute_budget

from conftest import make_plan, make_tx

TODAY = "2025-09-20"

PLAN = make_plan(opening_cents=250000, savings_goal_cents=20000, buffer_cents=10000)
NECESSARY = [
    {"id": 1, "name": "吃饭", "category": "餐饮", "amount_cents": 90000},
    {"id": 2, "name": "交通", "category": "交通", "amount_cents": 15000},
]
BASE_TX = [make_tx("2025-09-05", 30000, category="餐饮")]


def _budget(transactions=None, budgets=None):
    return compute_budget(PLAN, NECESSARY, budgets or [], transactions or BASE_TX, TODAY)


def _analyze(price_cents, category="娱乐社交", purpose="跑步时听歌", **overrides):
    budget = _budget()
    item = {
        "name": "蓝牙耳机",
        "price_cents": price_cents,
        "category": category,
        "purpose": purpose,
        "urgency": "medium",
        "has_alternative": False,
    }
    item.update(overrides)
    return analyze_purchase(budget, PLAN, NECESSARY, [], item)


def test_ok_when_within_free_amount():
    result = _analyze(15000)
    # 可用 220000；必要剩 60000+15000，加储蓄 20000、缓冲 10000 = 预留 105000；自由 115000
    assert result["available_before_cents"] == 220000
    assert result["free_before_cents"] == 115000
    assert result["available_after_cents"] == 205000
    assert result["free_after_cents"] == 100000
    assert result["verdict"] == "ok"
    assert result["advice_source"] == "rule"
    assert "1000.00" in result["advice"][0]


def test_risk_when_free_amount_goes_negative():
    result = _analyze(120000)
    assert result["free_after_cents"] == -5000
    assert result["verdict"] == "risk"
    assert any(impact["kind"] == "reserved" for impact in result["impacts"])
    assert any("缓冲" in text for text in result["advice"])


def test_insufficient_funds_when_price_exceeds_available():
    result = _analyze(230000)
    assert result["available_after_cents"] == -10000
    assert result["verdict"] == "insufficient"
    assert any(impact["kind"] == "deficit" for impact in result["impacts"])
    assert result["budget_gap_cents"] == 0


def test_necessary_category_overspend_marks_tight():
    # 餐饮是必要支出，已用 30000，剩 60000；买 70000 会超 10000
    result = _analyze(70000, category="餐饮", purpose="聚餐")
    assert result["category_kind"] == "necessary"
    assert result["category_remaining_before_cents"] == 60000
    assert result["category_remaining_after_cents"] == -10000
    assert result["budget_gap_cents"] == 10000
    assert result["verdict"] == "tight"
    assert any(impact["kind"] == "category" for impact in result["impacts"])


def test_missing_purpose_makes_information_insufficient():
    result = _analyze(10000, purpose="")
    assert result["verdict"] == "insufficient"
    assert result["can_advise"] is False
    assert any("解决" in text for text in result["missing_info"])


def test_focus_category_hint():
    plan = make_plan(focus_categories='["娱乐社交"]', opening_cents=250000)
    budget = compute_budget(plan, [], [], [], TODAY)
    result = analyze_purchase(
        budget,
        plan,
        [],
        [],
        {
            "name": "游戏皮肤",
            "price_cents": 6800,
            "category": "娱乐社交",
            "purpose": "和朋友一起玩",
            "urgency": "low",
            "has_alternative": True,
        },
    )
    assert result["focus_hit"] is True
    assert any(impact["kind"] == "focus" for impact in result["impacts"])
    assert any(impact["kind"] == "alternative" for impact in result["impacts"])


def test_no_plan_returns_no_plan_reason():
    result = analyze_purchase({"has_plan": False}, None, [], [], {"price_cents": 100, "category": "餐饮"})
    assert result["ok"] is False
    assert result["reason"] == "no_plan"


def test_advice_never_shames():
    for price in (5000, 90000, 300000):
        result = _analyze(price, purpose="上课记笔记")
        joined = " ".join(result["advice"])
        for banned in ("浪费", "乱花", "不自律", "败家", "你总是"):
            assert banned not in joined


def test_necessary_purchase_uses_remaining_reserve_only():
    # 买 70000 餐饮（必要支出剩 60000）：只有超出的 10000 挤占自由额度
    result = _analyze(70000, category="餐饮", purpose="聚餐")
    assert result["free_before_cents"] == 115000
    assert result["free_after_cents"] == 105000
    # 餐饮这一类被买空，只剩交通 15000 + 储蓄 20000 + 缓冲 10000
    assert result["reserved_after_cents"] == 45000
    assert result["verdict"] == "tight"


def test_purchase_before_necessary_category_does_not_touch_free_amount():
    # 餐饮还剩 60000，买 50000 完全在必要支出里，自由额度一分不动
    result = _analyze(50000, category="餐饮", purpose="聚餐")
    assert result["free_after_cents"] == result["free_before_cents"] == 115000
    assert result["verdict"] == "ok"


def test_impact_text_uses_yuan_not_cents():
    """测试报告问题 4：金额要格式化，不能把 23.50 元写成 2350.00 元。"""
    budgets = [{"id": 1, "category": "日用", "amount_cents": 50000}]
    transactions = [make_tx("2025-09-06", 2350, category="日用")]
    budget = compute_budget(PLAN, NECESSARY, budgets, transactions, TODAY)
    result = analyze_purchase(
        budget,
        PLAN,
        NECESSARY,
        budgets,
        {
            "name": "台灯",
            "price_cents": 10000,
            "category": "日用",
            "purpose": "宿舍学习用",
            "urgency": "medium",
            "has_alternative": False,
        },
    )
    detail = next(item["detail"] for item in result["impacts"] if item["kind"] == "category")
    assert "23.50" in detail
    assert "2350.00" not in detail


def test_planned_date_outside_plan_is_flagged():
    """测试报告问题 6：预计购买日期不在计划期内，不能给"在计划内"的结论。"""
    result = _analyze(15000, planned_date="2025-10-10")
    assert result["outside_plan"] is True
    assert result["verdict"] == "insufficient"
    assert result["verdict_label"] == "不在当前计划期"
    assert any(impact["kind"] == "period" for impact in result["impacts"])
    assert any("计划期" in text for text in result["missing_info"])


def test_simulation_matches_arithmetic_after_amounts():
    """有 transactions 时走"假设已买"重算，结果必须与算术推算一致。"""
    budget = _budget()
    item = {
        "name": "显示器",
        "price_cents": 60000,
        "category": "餐饮",
        "purpose": "宿舍用",
        "urgency": "medium",
        "has_alternative": False,
    }
    plain = analyze_purchase(budget, PLAN, NECESSARY, [], item)
    simulated = analyze_purchase(budget, PLAN, NECESSARY, [], item, BASE_TX)
    assert simulated["available_after_cents"] == plain["available_after_cents"]
    assert simulated["free_after_cents"] == plain["free_after_cents"]
    assert simulated["category_remaining_after_cents"] == plain["category_remaining_after_cents"]

"""红包 / 转账退回对「可用资金」的影响（2C 验收后的第二轮修复）。

背景：本轮之前的实现只让「消费退款」抵扣，红包/转账退回被整个忽略，
结果是「钱已经退回来了，可用资金却还少一笔」。

现在的口径分成两条线：

- **消费统计**（stats.py）：红包/转账退回不算消费，也不抵扣净消费；
- **可用资金**（budget.py）：只要那笔支出确实扣过本计划的可用资金，
  它的退回就要把钱还回来；但要遵守 A/B 口径、按时间顺序、累计不能超过已扣金额。

另外：红包/转账退回**不能**抵扣餐饮等消费分类的已花，也**不能**释放必要支出的预留。
"""

from __future__ import annotations

from app.services import budget as budget_mod

OPENING = 200000  # 2000 元


def _plan(**overrides) -> dict:
    plan = {
        "id": 1,
        "mode": "total",
        "mode_label": "全额口径",
        "start_date": "2025-09-01",
        "end_date": "2025-09-30",
        "baseline_date": "2025-09-01",
        "include_baseline_day": 1,
        "opening_cents": OPENING,
        "savings_goal_cents": 0,
        "buffer_cents": 0,
        "focus_categories": [],
        "is_demo": 0,
        "snapshot_at": None,
        "snapshot_tx_id": None,
        "rule_text": "",
    }
    plan.update(overrides)
    return plan


def _tx(
    trade_date: str,
    amount_cents: int,
    *,
    direction: str = "expense",
    nature: str | None = "consumption",
    category: str = "其他",
    status: str = "success",
    tx_id: int | None = None,
    **extra,
):
    tx = {
        "id": tx_id,
        "trade_date": trade_date,
        "amount_cents": amount_cents,
        "direction": direction,
        "status": status,
        "merchant": "测试商户",
        "category": category,
        "source": "manual",
        "is_demo": 0,
    }
    if nature is not None:
        tx["nature"] = nature
    tx.update(extra)
    return tx


def _run(transactions, *, plan=None, necessary=None, today="2025-09-20"):
    return budget_mod.compute_budget(
        plan or _plan(),
        necessary or [],
        [],
        transactions,
        today,
    )


# ---------------------------------------------------------------- 基本恢复
def test_redpacket_expense_then_full_refund_restores_available():
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", tx_id=1),
            _tx("2025-09-06", 10000, direction="refund", nature="redpacket", tx_id=2),
        ]
    )
    totals = result["totals"]
    assert totals["available_cents"] == OPENING
    assert totals["spent_cents"] == 0
    assert totals["refund_cents"] == 0  # 不是消费退款
    assert totals["fund_restore_cents"] == 10000
    assert result["totals"]["available_cents"] == OPENING


def test_transfer_expense_then_full_refund_restores_available():
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="transfer", tx_id=1),
            _tx("2025-09-06", 10000, direction="refund", nature="transfer", tx_id=2),
        ]
    )
    totals = result["totals"]
    assert totals["available_cents"] == OPENING
    assert totals["fund_restore_cents"] == 10000
    assert totals["refund_cents"] == 0


def test_partial_refund_only_restores_what_came_back():
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", tx_id=1),
            _tx("2025-09-06", 6000, direction="refund", nature="redpacket", tx_id=2),
        ]
    )
    assert result["totals"]["fund_restore_cents"] == 6000
    assert result["totals"]["available_cents"] == OPENING - 4000
    assert result["totals"]["fund_restore_unmatched_cents"] == 0


def test_multiple_refunds_never_restore_more_than_the_expense():
    """同一笔 100 的红包被退两次（各 60）：最多恢复 100，多出来的 20 挂起。"""
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", tx_id=1),
            _tx("2025-09-06", 6000, direction="refund", nature="redpacket", tx_id=2),
            _tx("2025-09-07", 6000, direction="refund", nature="redpacket", tx_id=3),
        ]
    )
    totals = result["totals"]
    assert totals["fund_restore_cents"] == 10000
    assert totals["available_cents"] == OPENING
    assert totals["fund_restore_unmatched_cents"] == 2000


def test_refund_without_any_matching_expense_is_flagged_not_guessed():
    result = _run(
        [_tx("2025-09-06", 10000, direction="refund", nature="redpacket", tx_id=1)]
    )
    totals = result["totals"]
    assert totals["fund_restore_cents"] == 0
    assert totals["available_cents"] == OPENING
    assert totals["fund_restore_unmatched_cents"] == 10000
    assert totals["fund_restore_unmatched"][0]["reason"]
    assert any("红包/转账退回" in text for text in result["warnings"])


def test_refund_cannot_match_a_future_expense():
    """先退回、后支出：不能拿未来的支出当额度。"""
    result = _run(
        [
            _tx("2025-09-06", 10000, direction="refund", nature="redpacket", tx_id=1),
            _tx("2025-09-10", 10000, nature="redpacket", tx_id=2),
        ]
    )
    assert result["totals"]["fund_restore_cents"] == 0
    assert result["totals"]["available_cents"] == OPENING - 10000
    assert result["totals"]["fund_restore_unmatched_cents"] == 10000


def test_refund_does_not_touch_the_failed_or_pending_expense():
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", status="failed", tx_id=1),
            _tx("2025-09-06", 10000, direction="refund", nature="redpacket", tx_id=2),
        ]
    )
    assert result["totals"]["fund_restore_cents"] == 0
    assert result["totals"]["available_cents"] == OPENING


# ------------------------------------------------- 不能抵扣消费分类 / 不能释放预留
def test_fund_restore_does_not_pay_back_a_consumption_category():
    """红包支出记在「餐饮」上又退回：可用资金恢复，但餐饮的已花不能被抵掉。"""
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", category="餐饮", tx_id=1),
            _tx("2025-09-06", 10000, direction="refund", nature="redpacket", category="餐饮", tx_id=2),
        ]
    )
    by_cat = {item["category"]: item["spent_cents"] for item in result["by_category"]}
    assert by_cat["餐饮"] == 10000  # 没有被"退回"这个词抹掉
    assert result["totals"]["available_cents"] == OPENING  # 但钱确实回来了


def test_fund_restore_does_not_release_necessary_reserve():
    necessary = [
        {"id": 1, "name": "吃饭", "category": "餐饮", "amount_cents": 90000, "sort_order": 0},
    ]
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", category="餐饮", tx_id=1),
            _tx("2025-09-06", 10000, direction="refund", nature="redpacket", category="餐饮", tx_id=2),
        ],
        necessary=necessary,
    )
    row = result["necessary"][0]
    assert row["spent_cents"] == 10000  # 餐饮的"已花"没变
    assert row["reserved_cents"] == 80000  # 预留也照旧
    assert result["totals"]["available_cents"] == OPENING


# ---------------------------------------------------------------- 与消费退款并存
def test_consumption_refund_still_works_the_old_way():
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="consumption", category="餐饮", tx_id=1),
            _tx("2025-09-06", 10000, direction="refund", nature="refund", category="餐饮", tx_id=2),
        ]
    )
    totals = result["totals"]
    assert totals["refund_cents"] == 10000
    assert totals["fund_restore_cents"] == 0
    assert totals["available_cents"] == OPENING
    by_cat = {item["category"]: item["spent_cents"] for item in result["by_category"]}
    assert by_cat.get("餐饮", 0) == 0


def test_consumption_and_fund_restore_are_reported_separately():
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", tx_id=1),
            _tx("2025-09-05", 8000, nature="consumption", category="餐饮", tx_id=2),
            _tx("2025-09-06", 10000, direction="refund", nature="redpacket", tx_id=3),
            _tx("2025-09-06", 8000, direction="refund", nature="refund", category="餐饮", tx_id=4),
        ]
    )
    totals = result["totals"]
    assert totals["refund_cents"] == 8000  # 消费退款
    assert totals["fund_restore_cents"] == 10000  # 红包退回，单独放
    assert totals["available_cents"] == OPENING


# ---------------------------------------------------------------- A / B 口径
def test_remaining_mode_refund_of_preexisting_expense_is_not_restored():
    """B 口径：红包是基线日之前发的（已经含在余额里），退回时不能再"还一次"。"""
    plan = _plan(
        mode="remaining",
        baseline_date="2025-09-10",
        include_baseline_day=0,
        opening_cents=100000,
    )
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", tx_id=1),
            _tx("2025-09-12", 10000, direction="refund", nature="redpacket", tx_id=2),
        ],
        plan=plan,
    )
    totals = result["totals"]
    assert totals["fund_restore_cents"] == 0
    assert totals["available_cents"] == 100000
    assert totals["fund_restore_unmatched_cents"] == 10000


def test_remaining_mode_refund_of_expense_after_snapshot_is_restored():
    plan = _plan(
        mode="remaining",
        baseline_date="2025-09-10",
        include_baseline_day=0,
        opening_cents=100000,
        snapshot_tx_id=1,
    )
    result = _run(
        [
            _tx("2025-09-12", 10000, nature="redpacket", tx_id=2),
            _tx("2025-09-13", 10000, direction="refund", nature="redpacket", tx_id=3),
        ],
        plan=plan,
    )
    totals = result["totals"]
    assert totals["fund_restore_cents"] == 10000
    assert totals["available_cents"] == 100000


def test_refund_outside_plan_period_is_ignored():
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", tx_id=1),
            _tx("2025-10-02", 10000, direction="refund", nature="redpacket", tx_id=2),
        ]
    )
    assert result["totals"]["fund_restore_cents"] == 0
    assert result["totals"]["available_cents"] == OPENING - 10000


def test_unclear_nature_refund_is_never_restored():
    result = _run(
        [
            _tx("2025-09-05", 10000, nature="redpacket", tx_id=1),
            _tx("2025-09-06", 10000, direction="refund", nature="other", tx_id=2),
        ]
    )
    totals = result["totals"]
    assert totals["fund_restore_cents"] == 0
    assert totals["refund_cents"] == 0
    assert totals["ignored"]["refund_unclear"] == 1
    assert totals["available_cents"] == OPENING - 10000
    assert any("性质" in text for text in result["warnings"])


# ---------------------------------------------------------------- 接口层：一处算、处处一致
PLAN_PAYLOAD = {
    "mode": "total",
    "start_date": "2025-09-01",
    "end_date": "2025-09-30",
    "opening_cents": OPENING,
    "savings_goal_cents": 0,
    "buffer_cents": 0,
    "focus_categories": [],
    "necessary": [],
    "category_budgets": [],
}


def _add(client, **payload):
    response = client.post("/api/transactions", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_api_overview_plan_and_purchase_preview_agree(client):
    """概览、预算页、购买分析必须用同一份预算结果（不能各算各的）。"""
    assert client.put("/api/plan", json=PLAN_PAYLOAD).status_code == 200
    _add(
        client,
        trade_date="2025-09-05",
        amount_cents=10000,
        direction="expense",
        status="success",
        merchant="发红包给同学",
        category="其他",
        nature="redpacket",
    )
    _add(
        client,
        trade_date="2025-09-06",
        amount_cents=10000,
        direction="refund",
        status="success",
        merchant="红包退回",
        category="其他",
        nature="redpacket",
    )

    overview = client.get("/api/overview").json()
    assert overview["budget"]["totals"]["available_cents"] == OPENING
    assert overview["budget"]["totals"]["fund_restore_cents"] == 10000

    plan = client.get("/api/plan").json()
    assert plan["budget"]["totals"]["available_cents"] == OPENING

    preview = client.post(
        "/api/purchases/preview",
        json={
            "name": "耳机",
            "price_cents": 10000,
            "category": "娱乐社交",
            "purpose": "跑步时听歌",
            "urgency": "medium",
            "has_alternative": False,
            "planned_date": "2025-09-10",
        },
    )
    assert preview.status_code == 200, preview.text
    analysis = preview.json()["analysis"]
    assert analysis["available_before_cents"] == OPENING
    assert analysis["available_after_cents"] == OPENING - 10000

    summary = client.get(
        "/api/stats/summary", params={"start": "2025-09-01", "end": "2025-09-30"}
    ).json()["summary"]
    # 消费口径仍然是 0：红包不算消费、退回也不算退款抵扣
    assert summary["totals"]["consumption_cents"] == 0
    assert summary["net_cents"] == 0

# ---------------------------------------------------------------- 导入预览必须与写入后一致
def test_import_preview_uses_the_same_budget_rules():
    """导入预览里构造的"假想交易"必须带上性质，否则红包退回会被当成消费退款。"""
    from app.services import import_commit

    plan_row = _plan()
    ctx = {
        "plan_row": plan_row,
        "necessary": [],
        "category_budgets": [],
        "transactions": [],
    }
    included = [
        {
            "values": {
                "trade_date": "2025-09-05",
                "amount_cents": 10000,
                "direction": "expense",
                "status": "success",
                "merchant": "发红包",
                "category": "其他",
                "nature": "redpacket",
            },
            "excluded": None,
        },
        {
            "values": {
                "trade_date": "2025-09-06",
                "amount_cents": 10000,
                "direction": "refund",
                "status": "success",
                "merchant": "红包退回",
                "category": "其他",
                "nature": "redpacket",
            },
            "excluded": None,
        },
    ]
    after = import_commit._budget_with_rows(ctx, included)
    assert after["totals"]["available_cents"] == OPENING
    assert after["totals"]["fund_restore_cents"] == 10000
    assert after["totals"]["refund_cents"] == 0
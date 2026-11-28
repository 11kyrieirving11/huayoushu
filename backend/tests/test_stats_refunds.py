"""阶段 2C 验收问题一、二的回归测试。

三件事必须同时成立：
1. 「收支方向」和「交易性质」分别统计——收到的转账/红包既是收入，也按性质计数，
   但它们绝不进消费合计、分类占比、商户排行；
2. 只有**消费退款**能抵扣消费；红包退回、转账退回、性质不明的退款都不抵扣，
   净消费可以为负（跨期退款），不做下界保护；
3. 失败 / 关闭 / 待确认的记录不进任何已确认金额。

这些用例都走真实接口 `/api/stats/summary`，用的是 conftest 里的临时库，不碰正式库。
"""

from __future__ import annotations


def add_tx(
    *,
    trade_date="2026-10-05",
    amount_cents=1000,
    direction="expense",
    status="success",
    merchant="食堂",
    product="",
    category="餐饮",
    source="manual",
    nature="consumption",
    category_source="rule",
    platform="alipay",
):
    from app import db

    with db.connect() as conn:
        cursor = conn.execute(
            "INSERT INTO transactions (trade_date, amount_cents, direction, status, merchant,"
            " product, category, source, nature, category_source, external_platform, is_demo,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,0,datetime('now'),datetime('now'))",
            (
                trade_date,
                amount_cents,
                direction,
                status,
                merchant,
                product,
                category,
                source,
                nature,
                category_source,
                platform,
            ),
        )
        return cursor.lastrowid


def summary_of(client, **params):
    response = client.get("/api/stats/summary", params=params)
    assert response.status_code == 200, response.text
    return response.json()["summary"]


def test_received_transfer_and_redpacket_count_as_income(client):
    """收到的转账 100 元 + 红包 20 元 → 收入 120 元，消费 0 元。"""
    add_tx(amount_cents=10000, direction="income", nature="transfer", merchant="张三", category="其他")
    add_tx(amount_cents=2000, direction="income", nature="redpacket", merchant="李四", category="其他")

    summary = summary_of(client)
    totals = summary["totals"]
    assert totals["income_cents"] == 12000
    assert totals["transfer_in_cents"] == 10000
    assert totals["redpacket_in_cents"] == 2000
    # 收到的钱不算消费，也不进分类/商户排行
    assert totals["consumption_cents"] == 0
    assert summary["net_cents"] == 0
    assert summary["by_category"] == []
    assert summary["top_merchants"] == []
    # 也没有被算成"支出"
    assert totals["expense_cents"] == 0


def test_income_and_nature_are_two_dimensions(client):
    """同一笔「收到的转账」既是收入、也是转账，两个维度都要记。"""
    add_tx(amount_cents=5000, direction="income", nature="transfer", merchant="王五", category="其他")
    summary = summary_of(client)
    totals = summary["totals"]
    assert totals["income_cents"] == 5000
    assert totals["transfer_in_cents"] == 5000
    assert totals["consumption_cents"] == 0
    # by_nature 里转账这一行同时记录了流入
    transfer_row = next(row for row in summary["by_nature"] if row["nature"] == "transfer")
    assert transfer_row["in_cents"] == 5000
    assert transfer_row["out_cents"] == 0


def test_redpacket_refund_does_not_offset_consumption(client):
    """发出红包 100 元后全额退回 → 消费 0、净消费 0（不是 −100）。"""
    add_tx(amount_cents=10000, direction="expense", nature="redpacket", merchant="红包", category="其他")
    add_tx(
        amount_cents=10000,
        direction="refund",
        nature="redpacket",
        merchant="微信红包",
        product="微信红包-退款",
        category="其他",
    )

    summary = summary_of(client)
    totals = summary["totals"]
    assert totals["consumption_cents"] == 0
    assert totals["consumption_refund_cents"] == 0
    assert totals["non_consumption_refund_cents"] == 10000
    assert totals["redpacket_refund_cents"] == 10000
    assert totals["redpacket_out_cents"] == 10000
    assert summary["net_cents"] == 0
    assert summary["by_category"] == []


def test_transfer_refund_does_not_offset_consumption(client):
    """转账 100 元后全额退回 → 消费 0、净消费 0。"""
    add_tx(amount_cents=10000, direction="expense", nature="transfer", merchant="张三", category="其他")
    add_tx(
        amount_cents=10000,
        direction="refund",
        nature="transfer",
        merchant="张三",
        product="转账-退款",
        category="其他",
    )

    summary = summary_of(client)
    totals = summary["totals"]
    assert totals["consumption_cents"] == 0
    assert totals["consumption_refund_cents"] == 0
    assert totals["non_consumption_refund_cents"] == 10000
    assert totals["transfer_refund_cents"] == 10000
    assert summary["net_cents"] == 0


def test_consumption_refund_offsets_net_but_not_category_chart(client):
    """消费 100、消费退款 20 → 消费 100、净消费 80，分类占比仍按 100 算。"""
    add_tx(amount_cents=10000, category="餐饮", merchant="食堂")
    add_tx(amount_cents=2000, direction="refund", nature="refund", merchant="食堂", category="餐饮")

    summary = summary_of(client)
    totals = summary["totals"]
    assert totals["consumption_cents"] == 10000
    assert totals["consumption_refund_cents"] == 2000
    assert summary["net_cents"] == 8000
    # 分类图仍是退款前的口径，百分比也不会因为退款变小
    categories = {item["category"]: item for item in summary["by_category"]}
    assert categories["餐饮"]["amount_cents"] == 10000
    assert categories["餐饮"]["pct"] == 100.0


def test_cross_period_refund_can_make_net_negative(client):
    """本期消费 50、退的是上期买的 80 → 净消费 −30，允许为负，不强制归零。"""
    add_tx(amount_cents=5000, category="餐饮", merchant="食堂")
    add_tx(amount_cents=8000, direction="refund", nature="refund", merchant="京东", category="日用")

    summary = summary_of(client)
    assert summary["totals"]["consumption_cents"] == 5000
    assert summary["totals"]["consumption_refund_cents"] == 8000
    assert summary["net_cents"] == -3000


def test_unclear_refund_is_held_not_deducted(client):
    """性质认不出来的退款：不抵扣消费，单独挂起并给出提示。"""
    add_tx(amount_cents=10000, category="餐饮", merchant="食堂")
    # 性质是 other（不认得了），说明里也没有红包/转账字样
    add_tx(
        amount_cents=4000,
        direction="refund",
        nature="other",
        merchant="某商户",
        product="",
        category="餐饮",
    )

    summary = summary_of(client)
    totals = summary["totals"]
    assert totals["consumption_refund_cents"] == 0
    assert totals["refund_unclear_cents"] == 4000
    assert totals["refund_unclear_count"] == 1
    assert summary["net_cents"] == 10000
    assert "看不出" in summary["refund_note"]
    detail = summary["refund_detail"][0]
    assert detail["scope"] == "unknown"
    assert detail["counted_in_net"] is False


def test_refund_scope_falls_back_to_text_when_nature_is_generic(client):
    """性质只写了「退款」，但说明里是红包退回 → 按红包退回处理，并留下依据。"""
    add_tx(amount_cents=10000, category="餐饮", merchant="食堂")
    add_tx(
        amount_cents=10000,
        direction="refund",
        nature="refund",
        merchant="微信红包",
        product="微信红包（单发）-退款",
        category="餐饮",
    )

    summary = summary_of(client)
    totals = summary["totals"]
    assert totals["consumption_refund_cents"] == 0
    assert totals["redpacket_refund_cents"] == 10000
    assert summary["net_cents"] == 10000
    detail = summary["refund_detail"][0]
    assert detail["scope"] == "redpacket"
    assert "红包" in detail["basis"]


def test_failed_closed_pending_are_not_counted(client):
    """失败 / 关闭 / 待确认：不进已确认收支，也不退不改净消费。"""
    add_tx(amount_cents=10000, category="餐饮", merchant="食堂")
    add_tx(amount_cents=2000, direction="refund", nature="refund", merchant="食堂", category="餐饮")
    add_tx(amount_cents=3000, status="failed", category="餐饮")
    add_tx(amount_cents=4000, status="closed", category="餐饮")
    add_tx(amount_cents=6000, direction="income", status="pending", nature="transfer", category="其他")
    add_tx(amount_cents=7000, direction="refund", status="pending", nature="refund", category="餐饮")

    summary = summary_of(client)
    totals = summary["totals"]
    assert totals["consumption_cents"] == 10000
    assert totals["consumption_refund_cents"] == 2000
    assert totals["income_cents"] == 0
    assert summary["net_cents"] == 8000
    assert totals["pending_count"] == 2
    assert totals["failed_count"] == 1
    assert totals["closed_count"] == 1


def test_monthly_keeps_consumption_and_other_refunds_apart(client):
    """月度里消费退款和其他退回分开记，避免月度净额被红包退回带偏。"""
    add_tx(trade_date="2026-10-05", amount_cents=10000, category="餐饮")
    add_tx(trade_date="2026-10-06", amount_cents=2000, direction="refund", nature="refund", category="餐饮")
    add_tx(
        trade_date="2026-10-07",
        amount_cents=10000,
        direction="refund",
        nature="redpacket",
        product="微信红包-退款",
        category="其他",
    )

    summary = summary_of(client)
    month = next(row for row in summary["monthly"] if row["month"] == "2026-10")
    assert month["expense_cents"] == 10000
    assert month["refund_cents"] == 2000
    assert month["other_refund_cents"] == 10000

"""阶段 2C：全量统计接口的口径（消费 vs 转账 vs 退款，净消费可能为负）。"""

from __future__ import annotations

from app import db


def add_tx(
    *,
    trade_date="2026-10-05",
    amount_cents=1000,
    direction="expense",
    status="success",
    merchant="食堂",
    category="餐饮",
    source="manual",
    nature="consumption",
    category_source="rule",
    platform="alipay",
    is_demo=0,
):
    with db.connect() as conn:
        cursor = conn.execute(
            "INSERT INTO transactions (trade_date, amount_cents, direction, status, merchant,"
            " category, source, nature, category_source, external_platform, is_demo,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
            (trade_date, amount_cents, direction, status, merchant, category, source,
             nature, category_source, platform, is_demo),
        )
        return cursor.lastrowid


def get_summary(client, **params):
    response = client.get("/api/stats/summary", params=params)
    assert response.status_code == 200, response.text
    return response.json()["summary"]


def test_empty_database_is_honest(client):
    summary = get_summary(client)
    assert summary["totals"]["consumption_cents"] == 0
    assert summary["totals"]["count"] == 0
    assert summary["by_category"] == []
    assert summary["net_cents"] == 0
    assert "不代表整月全部流水" in summary["completeness"]["text"]
    assert summary["range"]["start"] is None


def test_consumption_transfer_refund_are_separated(client):
    add_tx(amount_cents=3000, category="餐饮")
    add_tx(amount_cents=2000, category="交通", merchant="公交")
    add_tx(amount_cents=5000, direction="transfer", nature="transfer", category="其他", merchant="转账")
    add_tx(amount_cents=1000, direction="refund", nature="refund", category="餐饮", merchant="食堂")
    add_tx(amount_cents=8000, direction="income", nature="other", category="其他", merchant="工资")
    add_tx(amount_cents=900, status="failed")
    add_tx(amount_cents=700, status="pending")

    summary = get_summary(client)
    totals = summary["totals"]
    assert totals["consumption_cents"] == 5000
    assert totals["transfer_cents"] == 5000
    assert totals["refund_cents"] == 1000
    assert totals["income_cents"] == 8000
    assert totals["pending_count"] == 1
    assert totals["failed_count"] == 1
    assert summary["net_cents"] == 4000
    # 转账不进分类占比
    categories = {item["category"]: item for item in summary["by_category"]}
    assert set(categories) == {"餐饮", "交通"}
    assert categories["餐饮"]["pct"] == 60.0
    assert categories["交通"]["pct"] == 40.0


def test_net_can_be_negative_and_is_not_hidden(client):
    add_tx(amount_cents=3000, category="餐饮")
    add_tx(amount_cents=5000, direction="refund", nature="refund", category="餐饮", merchant="食堂")
    summary = get_summary(client)
    assert summary["net_cents"] == -2000


def test_all_zero_amounts_do_not_break_percentages(client):
    # 只有退款、没有消费：不能出现除零或 NaN
    add_tx(amount_cents=1200, direction="refund", nature="refund", category="餐饮")
    summary = get_summary(client)
    assert summary["totals"]["consumption_cents"] == 0
    assert summary["by_category"] == []
    assert summary["net_cents"] == -1200


def test_date_range_filter(client):
    add_tx(trade_date="2026-09-30", amount_cents=1000)
    add_tx(trade_date="2026-10-01", amount_cents=2000)
    add_tx(trade_date="2026-10-20", amount_cents=3000)

    summary = get_summary(client, start="2026-10-01", end="2026-10-31")
    assert summary["totals"]["consumption_cents"] == 5000
    assert summary["range"]["filtered"] is True

    summary = get_summary(client, start="2026-10-02")
    assert summary["totals"]["consumption_cents"] == 3000


def test_category_and_platform_filters(client):
    add_tx(amount_cents=1000, category="餐饮", platform="alipay")
    add_tx(amount_cents=2000, category="交通", platform="wechat")

    only_food = get_summary(client, category="餐饮")
    assert only_food["totals"]["consumption_cents"] == 1000

    only_wechat = get_summary(client, platform="wechat")
    assert only_wechat["totals"]["consumption_cents"] == 2000


def test_top_merchants_are_grouped_beyond_ten(client):
    for index in range(12):
        add_tx(amount_cents=(12 - index) * 100, merchant=f"商户{index:02d}")
    summary = get_summary(client)
    assert len(summary["top_merchants"]) == 11
    last = summary["top_merchants"][-1]
    assert last["grouped"] is True
    assert last["merchant"].startswith("其他 ")
    total = sum(item["amount_cents"] for item in summary["top_merchants"])
    assert total == summary["totals"]["consumption_cents"]


def test_uncategorized_rows_are_counted_for_completeness(client):
    add_tx(amount_cents=1000, category="其他", category_source="default")
    summary = get_summary(client)
    assert summary["completeness"]["missing_category_count"] == 1
    rows = {item["source"]: item["count"] for item in summary["completeness"]["by_category_source"]}
    assert rows["default"] == 1


def test_demo_flag_is_reported(client):
    add_tx(amount_cents=1000, is_demo=1)
    summary = get_summary(client)
    assert summary["completeness"]["has_demo"] is True


def test_invalid_range_is_rejected(client):
    response = client.get("/api/stats/summary", params={"start": "2026-10-31", "end": "2026-10-01"})
    assert response.status_code == 422
    assert "开始日期" in response.json()["detail"]

    response = client.get("/api/stats/summary", params={"start": "2026/10/01"})
    assert response.status_code == 422


def test_daily_and_monthly_series(client):
    add_tx(trade_date="2026-10-01", amount_cents=1000)
    add_tx(trade_date="2026-10-01", amount_cents=500)
    add_tx(trade_date="2026-11-02", amount_cents=2000)
    summary = get_summary(client)
    daily = {item["date"]: item["expense_cents"] for item in summary["daily"]}
    assert daily["2026-10-01"] == 1500
    monthly = {item["month"]: item["expense_cents"] for item in summary["monthly"]}
    assert monthly == {"2026-10": 1500, "2026-11": 2000}

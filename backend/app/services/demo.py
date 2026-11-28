"""演示数据（明确标注为模拟数据，可在「数据设置」里一键装载/移除）。

它只用于让第一次打开页面的人看到完整流程：预算 → 账单 → 图表 → 购买影响。
任何一条演示记录都带 is_demo=1，界面上会显示「模拟数据」标记。
"""

from __future__ import annotations

import json
from datetime import date, timedelta

from .. import db
from ..services.plans import month_range

DEMO_TAG = "[模拟数据]"


def remove_demo(conn, user_id: int | None = None) -> dict[str, int]:
    """只删"这个用户自己的"演示数据，别人的演示数据留着。"""
    removed_tx = conn.execute(
        "DELETE FROM transactions WHERE is_demo = 1 AND user_id IS ?", (user_id,)
    ).rowcount
    removed_purchase = conn.execute(
        "DELETE FROM purchases WHERE is_demo = 1 AND user_id IS ?", (user_id,)
    ).rowcount
    demo_plans = [
        row["id"]
        for row in conn.execute(
            "SELECT id FROM plans WHERE is_demo = 1 AND user_id IS ?", (user_id,)
        ).fetchall()
    ]
    for plan_id in demo_plans:
        conn.execute("DELETE FROM necessary_items WHERE plan_id = ?", (plan_id,))
        conn.execute("DELETE FROM category_budgets WHERE plan_id = ?", (plan_id,))
    removed_plan = conn.execute(
        "DELETE FROM plans WHERE is_demo = 1 AND user_id IS ?", (user_id,)
    ).rowcount
    return {
        "transactions": removed_tx,
        "purchases": removed_purchase,
        "plans": removed_plan,
    }


def _date_in_month(days_ago: int) -> str:
    month_start = date.fromisoformat(month_range()[0])
    target = date.today() - timedelta(days=days_ago)
    return max(target, month_start).isoformat()


def load_demo(conn, user_id: int | None = None) -> dict[str, object]:
    """装载演示数据。已有真实计划时拒绝，避免把用户自己的预算覆盖掉。"""
    real_plan = db.fetch_one(
        conn, "SELECT id FROM plans WHERE is_demo = 0 AND user_id IS ?", (user_id,)
    )
    if real_plan:
        raise ValueError("你已经有一份预算计划，装载演示数据会覆盖它。请先在「数据设置」清空数据，或先导出/记住现有参数。")

    remove_demo(conn, user_id)
    ts = db.now_iso()
    start, end = month_range()

    cursor = conn.execute(
        """
        INSERT INTO plans (mode, start_date, end_date, baseline_date, include_baseline_day,
                           opening_cents, savings_goal_cents, buffer_cents, focus_categories,
                           is_demo, created_at, updated_at, user_id)
        VALUES ('total', ?, ?, ?, 1, ?, ?, ?, ?, 1, ?, ?, ?)
        """,
        (
            start,
            end,
            start,
            300000,
            20000,
            10000,
            json.dumps(["餐饮", "娱乐社交"], ensure_ascii=False),
            ts,
            ts,
            user_id,
        ),
    )
    plan_id = int(cursor.lastrowid)

    necessary = [
        ("吃饭", "餐饮", 90000),
        ("交通", "交通", 15000),
        ("学习资料", "学习", 10000),
        ("住宿水电", "住宿水电", 60000),
    ]
    for index, (name, category, amount) in enumerate(necessary):
        conn.execute(
            "INSERT INTO necessary_items (plan_id, name, category, amount_cents, sort_order) VALUES (?,?,?,?,?)",
            (plan_id, name, category, amount, index),
        )
    for category, amount in [("娱乐社交", 20000), ("日用", 10000), ("其他", 5000)]:
        conn.execute(
            "INSERT INTO category_budgets (plan_id, category, amount_cents) VALUES (?,?,?)",
            (plan_id, category, amount),
        )

    def add(
        trade_date: str,
        amount: int,
        merchant: str,
        category: str,
        *,
        direction="expense",
        status="success",
        nature="consumption",
        note=DEMO_TAG,
    ):
        conn.execute(
            """
            INSERT INTO transactions (trade_date, amount_cents, direction, status, merchant, category,
                                      nature, category_source, source, note, is_demo, created_at,
                                      updated_at, user_id)
            VALUES (?,?,?,?,?,?,?,'user','manual',?,1,?,?,?)
            """,
            (trade_date, amount, direction, status, merchant, category, nature, note, ts, ts, user_id),
        )

    add(_date_in_month(12), 1250, "三食堂", "餐饮")
    add(_date_in_month(11), 2680, "美团外卖 · 麻辣香锅", "餐饮")
    add(_date_in_month(10), 400, "地铁 2 号线", "交通")
    add(_date_in_month(10), 2380, "美团外卖 · 黄焖鸡", "餐饮")
    add(_date_in_month(9), 4500, "超市 · 生活用品", "日用")
    add(_date_in_month(9), 1900, "图书馆打印", "学习")
    add(_date_in_month(8), 4990, "电影票 · 两张", "娱乐社交")
    add(_date_in_month(7), 1200, "食堂", "餐饮")
    add(_date_in_month(6), 3000, "话费充值", "通讯")
    add(_date_in_month(6), 2680, "美团外卖 · 冒菜", "餐饮")
    add(_date_in_month(5), 2150, "校内超市", "日用")
    add(_date_in_month(4), 500, "共享单车月卡", "交通")
    add(_date_in_month(3), 3600, "奶茶 · 三杯", "娱乐社交")
    add(_date_in_month(2), 1500, "食堂", "餐饮")
    add(_date_in_month(2), 8800, "教材 · 两本", "学习")
    # 收入：不计入支出
    add(
        _date_in_month(13),
        50000,
        "奖学金入账",
        "其他",
        direction="income",
        nature="other",
        note=DEMO_TAG + " 收入，不计入支出",
    )
    # 退款：退的是一笔消费，所以会抵扣同类消费
    add(
        _date_in_month(8),
        3990,
        "退货退款 · 台灯",
        "日用",
        direction="refund",
        nature="refund",
        note=DEMO_TAG + " 退款（消费退款，抵扣消费）",
    )
    # 转账：不计入消费
    add(
        _date_in_month(7),
        20000,
        "转到零钱通",
        "其他",
        direction="transfer",
        nature="transfer",
        note=DEMO_TAG + " 转账，不计入消费",
    )
    # 失败 / 待确认：不计入实际支出
    add(_date_in_month(5), 2500, "支付失败 · 外卖", "餐饮", status="failed", note=DEMO_TAG + " 失败交易")
    add(_date_in_month(4), 1850, "待确认 · 校内打印店", "学习", status="pending", note=DEMO_TAG + " 待确认")

    # 一条已确认购买的记录（会让统计里出现 purchase_confirm 来源）
    purchase_date = _date_in_month(3)
    cursor = conn.execute(
        """
        INSERT INTO transactions (trade_date, amount_cents, direction, status, merchant, category,
                                  nature, category_source, source, note, is_demo, created_at,
                                  updated_at, user_id)
        VALUES (?,?,'expense','success','台灯（确认购买）','日用','consumption','user','purchase_confirm',?,1,?,?,?)
        """,
        (purchase_date, 8900, DEMO_TAG + " 购买分析确认", ts, ts, user_id),
    )
    tx_id = int(cursor.lastrowid)
    conn.execute(
        """
        INSERT INTO purchases (plan_id, name, price_cents, purpose, urgency, has_alternative, category,
                               planned_date, status, analysis_json, transaction_id, purchase_date,
                               is_demo, created_at, decided_at, user_id)
        VALUES (?,?,?,?,?,0,'日用',?,'bought','{}',?,?,1,?,?,?)
        """,
        (
            plan_id,
            "台灯",
            8900,
            "晚上在宿舍看书",
            "medium",
            purchase_date,
            tx_id,
            purchase_date,
            ts,
            ts,
            user_id,
        ),
    )

    demo_tx_count = conn.execute(
        "SELECT COUNT(*) FROM transactions WHERE is_demo = 1 AND user_id IS ?", (user_id,)
    ).fetchone()[0]
    return {
        "plan_id": plan_id,
        "transactions": int(demo_tx_count),
        "message": "演示数据已装载，页面上的记录都会带「模拟数据」标记。",
    }

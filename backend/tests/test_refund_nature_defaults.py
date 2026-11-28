"""退款性质缺省时的处理（阶段 2C 验收问题二的收尾）。

这条规则很容易被后来的改动弄坏，所以单独锁住：

- 手动记一笔「退款」但没选性质 → 当消费退款（历史口径），能抵扣；
- 导入的「退款」行没有交易类型 → 当消费退款，但预览里明确写出这一假设；
- 性质被明确标成「其他」（判断不出）→ **不抵扣**，只挂起并提示核对。

第三种是这次修复的核心：红包退回、转账退回、判断不出的退款，都不能再悄悄
把消费金额抵掉。
"""

from __future__ import annotations

import uuid

from app.services import budget as budget_mod
from app.services import import_excel

CATEGORIES = ["餐饮", "交通", "学习", "日用", "娱乐社交", "医疗", "住宿水电", "通讯", "其他"]

PLAN = {
    "mode": "total",
    "start_date": "2025-09-01",
    "end_date": "2025-09-30",
    "baseline_date": "2025-09-01",
    "include_baseline_day": True,
    "opening_cents": 200000,
    "savings_goal_cents": 0,
    "buffer_cents": 0,
    "focus_categories": [],
    "necessary": [],
    "category_budgets": [],
}


def _tx(trade_date: str, amount_cents: int, *, direction: str = "expense", nature: str | None = None, **extra):
    tx = {
        "id": extra.pop("id", None),
        "trade_date": trade_date,
        "amount_cents": amount_cents,
        "direction": direction,
        "status": "success",
        "merchant": "测试商户",
        "category": "餐饮",
        "source": "manual",
        "is_demo": 0,
    }
    if nature is not None:
        tx["nature"] = nature
    tx.update(extra)
    return tx


# ---------------------------------------------------------------- 手动录入
def test_manual_refund_without_nature_is_consumption_refund(client):
    """手动记一笔退款、没选性质：仍然要能抵扣（老用户的行为不能变）。"""
    client.put("/api/plan", json=PLAN)
    client.post(
        "/api/transactions",
        json={
            "trade_date": "2025-09-05",
            "amount_cents": 10000,
            "direction": "expense",
            "status": "success",
            "merchant": "食堂",
            "category": "餐饮",
            "client_request_id": f"tx-{uuid.uuid4()}",
        },
    )
    created = client.post(
        "/api/transactions",
        json={
            "trade_date": "2025-09-06",
            "amount_cents": 10000,
            "direction": "refund",
            "status": "success",
            "merchant": "食堂退款",
            "category": "餐饮",
            "client_request_id": f"tx-{uuid.uuid4()}",
        },
    ).json()["item"]
    # 方向选退款时，性质自动记成"退款"，而不是停在"其他"
    assert created["nature"] == "refund"

    totals = client.get("/api/plan").json()["budget"]["totals"]
    assert totals["expense_cents"] == 10000
    assert totals["refund_cents"] == 10000
    assert totals["available_cents"] == 200000


def test_patch_direction_to_refund_sets_nature(client):
    """把已有记录改成"退款"方向时，性质跟着改，避免看起来像漏算了。"""
    client.put("/api/plan", json=PLAN)
    row = client.post(
        "/api/transactions",
        json={
            "trade_date": "2025-09-05",
            "amount_cents": 3000,
            "direction": "expense",
            "status": "success",
            "merchant": "超市",
            "category": "日用",
            "client_request_id": f"tx-{uuid.uuid4()}",
        },
    ).json()["item"]
    patched = client.patch(f"/api/transactions/{row['id']}", json={"direction": "refund"}).json()["item"]
    assert patched["direction"] == "refund"
    assert patched["nature"] == "refund"


# ---------------------------------------------------------------- 预算层
def test_budget_ignores_refund_with_unclear_nature():
    plan = _PLAN_ROW()
    transactions = [
        _tx("2025-09-05", 20000, nature="consumption", id=1),
        _tx("2025-09-06", 20000, direction="refund", nature="other", id=2),
    ]
    result = budget_mod.compute_budget(plan, [], [], transactions, "2025-09-20")
    assert result["totals"]["refund_cents"] == 0
    assert result["totals"]["ignored"]["refund_unclear"] == 1
    assert result["totals"]["available_cents"] == 180000


def test_redpacket_refund_restores_available_money():
    """红包发出去 100、又全额退回：钱回到手上，可用资金要恢复。

    这一条原来是反的（把 190000 当正确答案），2C 验收时用户指出：钱已经退回来了，
    可用资金却还少一笔。现在的口径是——红包退回**恢复可用资金**，但**不算消费退款**，
    也不许去抵任何消费分类或释放必要支出预留。
    """
    plan = _PLAN_ROW()
    transactions = [
        # 发红包 100：钱确实付出去了，所以可用资金要扣（expense_cents 记 10000）
        _tx("2025-09-05", 10000, nature="redpacket", id=1),
        _tx("2025-09-06", 10000, direction="refund", nature="redpacket", id=2),
    ]
    result = budget_mod.compute_budget(plan, [], [], transactions, "2025-09-20")
    totals = result["totals"]
    assert totals["expense_cents"] == 10000
    # 消费退款仍然是 0：红包退回不属于消费退款
    assert totals["refund_cents"] == 0
    # 但它单独记了一笔「非消费资金恢复」，并且真的把钱还回来了
    assert totals["fund_restore_cents"] == 10000
    assert totals["fund_restore_count"] == 1
    assert totals["fund_restore_unmatched_cents"] == 0
    assert totals["available_cents"] == 200000
    assert totals["spent_cents"] == 0
    # 它不能被当成"抵扣了其他类别的消费"
    assert result["by_category"] == [{"category": "餐饮", "spent_cents": 10000}]


def _PLAN_ROW() -> dict:
    """compute_budget 要的那份计划 dict（字段名和 DB 行一致）。"""
    return {
        "id": 1,
        "mode": "total",
        "mode_label": "全额口径",
        "start_date": "2025-09-01",
        "end_date": "2025-09-30",
        "baseline_date": "2025-09-01",
        "include_baseline_day": 1,
        "opening_cents": 200000,
        "savings_goal_cents": 0,
        "buffer_cents": 0,
        "focus_categories": [],
        "is_demo": 0,
        "snapshot_at": None,
        "snapshot_tx_id": None,
        "rule_text": "",
    }


# ---------------------------------------------------------------- 导入层
def _workbook(rows: list[list]) -> bytes:
    from io import BytesIO

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "账单"
    ws.append(["交易时间", "金额", "收/支", "交易状态", "商户", "分类", "原始交易编号"])
    for row in rows:
        ws.append(row)
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


MAPPING = {
    "trade_date": 0,
    "amount": 1,
    "direction": 2,
    "status": 3,
    "merchant": 4,
    "platform_category": 5,
    "external_id": 6,
}


def test_import_refund_without_nature_is_flagged_as_assumption():
    """导入的退款行没有交易类型：按消费退款处理，但预览里必须写清这是假设。"""
    data = _workbook(
        [
            ["2025-09-05 12:00:00", 100.0, "支出", "交易成功", "食堂", "餐饮美食", "N-1"],
            ["2025-09-06 12:00:00", 20.0, "退款", "交易成功", "食堂", "餐饮美食", "N-2"],
        ]
    )
    preview = import_excel.build_preview(
        data, sheet_name="账单", header_row=1, mapping=MAPPING, defaults=None, filename="退款.xlsx"
    )
    refund = [row for row in preview["rows"] if row["values"]["direction"] == "refund"]
    assert len(refund) == 1
    assert refund[0]["values"]["nature"] == "refund"
    codes = {issue["code"] for issue in refund[0]["issues"]}
    assert "refund_assumed_consumption" in codes
    assert "消费退款" in " ".join(issue["message"] for issue in refund[0]["issues"])


def test_import_redpacket_refund_keeps_redpacket_nature():
    """微信「红包-退款」：方向是退款，性质仍是红包，并提示不抵扣消费。

    真实微信账单里这一行的「收/支」写的是"收入"（钱回到口袋），
    所以这里复现成"收入 + 已全额退款"，和 2C 验收时的真实文件一致。
    """
    data = _workbook(
        [
            ["2025-09-05 12:00:00", 100.0, "支出", "支付成功", "微信红包", "微信红包（单发）", "W-1"],
            ["2025-09-06 12:00:00", 100.0, "收入", "已全额退款", "微信红包", "微信红包（单发）", "W-1"],
        ]
    )
    preview = import_excel.build_preview(
        data,
        sheet_name="账单",
        header_row=1,
        mapping={**MAPPING, "nature": 5},
        defaults=None,
        filename="微信.xlsx",
    )
    refund = [row for row in preview["rows"] if row["values"]["direction"] == "refund"]
    assert len(refund) == 1
    assert refund[0]["values"]["nature"] == "redpacket"
    codes = {issue["code"] for issue in refund[0]["issues"]}
    assert "refund_non_consumption" in codes

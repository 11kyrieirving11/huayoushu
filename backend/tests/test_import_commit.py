"""阶段 2B：确认导入的去重、冲突、余额归属与原子写入。

这些用例都走真实 HTTP（TestClient）+ 独立临时数据库（conftest 的 client fixture），
重点覆盖复测里点名的场景：重复导入、同号冲突、无编号的手动记账交叉、
预览后账本变化、重复确认、失败回滚、余额归属按计划与快照生效。
"""

from __future__ import annotations

import io
from datetime import date, datetime

import pytest
from openpyxl import Workbook

from app.services import import_store

from test_import_api import HEADER, upload, xlsx_bytes  # noqa: F401  (复用 2A 的构造器)


# ---------------------------------------------------------------- fixtures & helpers


def plan_payload(**overrides) -> dict:
    payload = {
        "mode": "total",
        "start_date": "2025-09-01",
        "end_date": "2025-09-30",
        "baseline_date": "2025-09-01",
        "include_baseline_day": True,
        "opening_cents": 300000,
        "savings_goal_cents": 0,
        "buffer_cents": 0,
        "focus_categories": [],
        "necessary": [],
        "category_budgets": [],
    }
    payload.update(overrides)
    return payload


MAPPING = {
    "trade_date": 0,
    "amount": 1,
    "direction": 2,
    "status": 3,
    "merchant": 4,
    "category": 5,
    "note": 6,
    "external_id": 7,
}


def upload_rows(client, rows: list[list], filename: str = "账单.xlsx") -> dict:
    response = upload(client, filename=filename, data=xlsx_bytes(rows))
    assert response.status_code == 200, response.text
    return response.json()


def check(client, file_id: str, *, platform: str = "alipay", **overrides) -> dict:
    payload = {
        "file_id": file_id,
        "sheet": "账单",
        "header_row": 1,
        "platform": platform,
        "mapping": MAPPING,
        "defaults": {"direction": "", "status": "", "category": ""},
        "edits": [],
        "excluded_rows": [],
        "include_rows": [],
        "ownership": [],
    }
    payload.update(overrides)
    response = client.post("/api/import/check", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def commit(client, check_id: int, request_key: str = "req-commit-0001"):
    return client.post(
        "/api/import/commit",
        json={"check_id": check_id, "client_request_id": request_key},
    )


def budget_of(client) -> dict:
    response = client.get("/api/plan")
    assert response.status_code == 200
    return response.json()["budget"]


def tx_count(client) -> int:
    return client.get("/api/transactions").json()["total"]


def save_plan(client, **overrides):
    payload = plan_payload(**overrides)
    response = client.put("/api/plan", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------- 1. 正常导入


def test_check_does_not_write_ledger(client):
    save_plan(client)
    data = upload_rows(
        client,
        [
            [datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"],
            [datetime(2025, 9, 6, 18, 30), 22.0, "支出", "成功", "外卖", "餐饮", "", "T-2"],
        ],
    )
    result = check(client, data["file"]["file_id"])

    assert result["writes_ledger"] is False
    assert tx_count(client) == 0, "检查阶段不能写账本"
    summary = result["summary"]
    assert summary["totals"]["new"] == 2
    assert summary["totals"]["included"] == 2
    assert summary["amounts"]["included_expense_cents"] == 3750
    # 检查结果落库了，刷新还能看到
    batch = client.get(f"/api/import/batches/{result['check_id']}").json()["batch"]
    assert batch["status"] == "checked"


def test_commit_writes_rows_and_updates_budget(client):
    save_plan(client)
    data = upload_rows(
        client,
        [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]],
    )
    checked = check(client, data["file"]["file_id"])
    response = commit(client, checked["check_id"])
    assert response.status_code == 200, response.text
    result = response.json()

    assert result["created"] == 1
    assert tx_count(client) == 1
    rows = client.get("/api/transactions").json()["items"]
    assert rows[0]["amount_cents"] == 1550
    assert rows[0]["source"] == "excel"
    assert rows[0]["external_id"] == "T-1"
    assert rows[0]["external_platform"] == "alipay"
    assert rows[0]["import_row_no"] == 2
    assert budget_of(client)["totals"]["spent_cents"] == 1550

    batch = client.get(f"/api/import/batches/{checked['check_id']}").json()["batch"]
    assert batch["status"] == "committed"
    assert batch["result"]["created"] == 1


def test_logged_in_user_can_commit_own_uploaded_file(client_test):
    from conftest import create_account, login

    user = create_account(client_test, username="excel_owner", password="ExcelPass1!")
    login(client_test, username="excel_owner", password="ExcelPass1!")

    uploaded = upload_rows(
        client_test,
        [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-owner"]],
    )
    checked = check(client_test, uploaded["file"]["file_id"])

    response = commit(client_test, checked["check_id"], "req-owner-commit-01")

    assert response.status_code == 200, response.text
    assert response.json()["created"] == 1
    rows = client_test.get("/api/transactions").json()["items"]
    assert len(rows) == 1
    assert rows[0]["user_id"] == user["id"]


# ---------------------------------------------------------------- 2. 重复导入


def test_same_file_imported_twice_is_caught_as_duplicate(client):
    save_plan(client)
    rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    first = upload_rows(client, rows)
    first_check = check(client, first["file"]["file_id"])
    assert commit(client, first_check["check_id"], "req-first-0001").json()["created"] == 1

    second = upload_rows(client, rows, filename="账单-再来一次.xlsx")
    second_check = check(client, second["file"]["file_id"])
    summary = second_check["summary"]
    assert summary["totals"]["duplicate"] == 1
    assert summary["totals"]["included"] == 0
    assert summary["rows"][0]["basis"]["kind"] == "same_external_id"

    result = commit(client, second_check["check_id"], "req-second-002").json()
    assert result["created"] == 0
    assert tx_count(client) == 1, "重复文件不能再写一笔"


def test_duplicate_in_the_same_file_is_conflict(client):
    save_plan(client)
    rows = [
        [datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-9"],
        [datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-9"],
    ]
    data = upload_rows(client, rows)
    summary = check(client, data["file"]["file_id"])["summary"]
    assert summary["totals"]["new"] == 1
    assert summary["totals"]["conflict"] == 1
    assert summary["rows"][1]["basis"]["kind"] == "duplicate_in_file"


# ---------------------------------------------------------------- 3. 同号冲突


def test_same_external_id_with_different_amount_is_conflict(client):
    save_plan(client)
    rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data = upload_rows(client, rows)
    first = check(client, data["file"]["file_id"])
    commit(client, first["check_id"], "req-conflict-01")

    altered = [[datetime(2025, 9, 5, 12, 0), 20.0, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data2 = upload_rows(client, altered, filename="改动过.xlsx")
    summary = check(client, data2["file"]["file_id"])["summary"]
    conflict = summary["rows"][0]
    assert conflict["status"] == "conflict"
    assert "金额" in conflict["basis"]["reason"]
    assert conflict["include"] is False, "冲突默认不导入"


def test_conflict_can_be_included_on_user_request(client):
    save_plan(client)
    first_rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data = upload_rows(client, first_rows)
    commit(client, check(client, data["file"]["file_id"])["check_id"], "req-keep-0001")

    altered = [[datetime(2025, 9, 5, 12, 0), 20.0, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data2 = upload_rows(client, altered, filename="改动过.xlsx")
    checked = check(client, data2["file"]["file_id"], include_rows=[2])
    assert checked["summary"]["rows"][0]["include"] is True
    result = commit(client, checked["check_id"], "req-keep-0002").json()
    assert result["created"] == 1
    assert result["kept_anyway"] == [2]
    assert tx_count(client) == 2


# ---------------------------------------------------------------- 4. 平台隔离


def test_unknown_platform_does_not_match_another_platform(client):
    save_plan(client)
    rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data = upload_rows(client, rows)
    commit(client, check(client, data["file"]["file_id"], platform="alipay")["check_id"], "req-plat-0001")

    data2 = upload_rows(client, rows, filename="微信账单.xlsx")
    summary = check(client, data2["file"]["file_id"], platform="wechat")["summary"]
    assert summary["totals"]["duplicate"] == 0, "不同平台的同号不能当成同一笔"
    assert summary["totals"]["new"] == 1


# ---------------------------------------------------------------- 5. 与手动记账 / 购买确认交叉


def test_manual_transaction_is_flagged_as_suspected(client):
    save_plan(client)
    manual = client.post(
        "/api/transactions",
        json={
            "trade_date": "2025-09-05",
            "amount_cents": 1550,
            "direction": "expense",
            "status": "success",
            "merchant": "三食堂",
            "category": "餐饮",
            "note": "",
        },
    )
    assert manual.status_code == 200

    rows = [[date(2025, 9, 5), 15.5, "支出", "成功", "三食堂", "餐饮", "", ""]]
    data = upload_rows(client, rows)
    summary = check(client, data["file"]["file_id"])["summary"]
    row = summary["rows"][0]
    assert row["status"] == "suspected"
    assert row["include"] is False
    result = commit(client, check(client, data["file"]["file_id"])["check_id"], "req-susp-0001").json()
    assert result["created"] == 0
    assert tx_count(client) == 1


def test_suspected_row_can_be_kept_as_second_record(client):
    save_plan(client)
    client.post(
        "/api/transactions",
        json={
            "trade_date": "2025-09-05",
            "amount_cents": 1550,
            "direction": "expense",
            "status": "success",
            "merchant": "三食堂",
            "category": "餐饮",
            "note": "",
        },
    )
    rows = [[date(2025, 9, 5), 15.5, "支出", "成功", "三食堂", "餐饮", "", ""]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"], include_rows=[2])
    assert checked["summary"]["rows"][0]["include"] is True
    result = commit(client, checked["check_id"], "req-susp-0002").json()
    assert result["created"] == 1
    assert tx_count(client) == 2, "用户确认是两笔真实消费时应当都能进账本"


def test_purchase_confirm_is_flagged_as_suspected(client):
    save_plan(client)
    preview = client.post(
        "/api/purchases/preview",
        json={
            "name": "台灯",
            "price_cents": 8900,
            "category": "日用",
            "purpose": "学习用",
            "urgency": "medium",
            "has_alternative": False,
            "planned_date": "2025-09-10",
        },
    )
    assert preview.status_code == 200, preview.text
    confirmed = client.post(
        "/api/purchases/confirm",
        json={
            "name": "台灯",
            "price_cents": 8900,
            "category": "日用",
            "purpose": "学习用",
            "urgency": "medium",
            "has_alternative": False,
            "planned_date": "2025-09-10",
            "client_request_id": "purchase-req-01",
            "purchase_date": "2025-09-10",
        },
    )
    assert confirmed.status_code == 200, confirmed.text

    rows = [[date(2025, 9, 10), 89.0, "支出", "成功", "台灯", "日用", "", ""]]
    data = upload_rows(client, rows, filename="含台灯的账单.xlsx")
    summary = check(client, data["file"]["file_id"])["summary"]
    assert summary["rows"][0]["status"] == "suspected"
    assert summary["rows"][0]["basis"]["existing"]["source"] == "purchase_confirm"


# ---------------------------------------------------------------- 6. 预览后账本变化


def test_ledger_change_between_check_and_commit_is_skipped(client):
    save_plan(client)
    rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])
    assert checked["summary"]["totals"]["new"] == 1

    # 检查之后，用户在另一个标签页手动记了同一笔（模拟"账本变了"）
    client.post(
        "/api/transactions",
        json={
            "trade_date": "2025-09-05",
            "amount_cents": 1550,
            "direction": "expense",
            "status": "success",
            "merchant": "三食堂",
            "category": "餐饮",
            "note": "",
        },
    )

    result = commit(client, checked["check_id"], "req-changed-01").json()
    assert result["created"] == 0, "账本已经变了，不能再写一笔一样的"
    assert tx_count(client) == 1
    assert any("账本" in item["reason"] for item in result["skipped"])


# ---------------------------------------------------------------- 7. 幂等与并发


def test_repeat_commit_with_same_request_key_is_idempotent(client):
    save_plan(client)
    rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])

    first = commit(client, checked["check_id"], "req-idem-0001").json()
    second = commit(client, checked["check_id"], "req-idem-0001").json()

    assert first["created"] == 1
    assert second["created"] == 0
    assert second["duplicate_request"] is True
    assert tx_count(client) == 1


def test_commit_with_another_request_key_is_rejected(client):
    save_plan(client)
    rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])
    commit(client, checked["check_id"], "req-dup-0001")

    again = commit(client, checked["check_id"], "req-dup-0002")
    assert again.status_code == 409
    assert "已经导入过" in again.json()["detail"]
    assert tx_count(client) == 1


def test_failed_commit_rolls_back_everything(client, monkeypatch):
    save_plan(client)
    rows = [
        [datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"],
        [datetime(2025, 9, 6, 12, 0), 22.0, "支出", "成功", "外卖", "餐饮", "", "T-2"],
    ]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])

    from app.routers import transactions as tx_router

    real_insert = tx_router.insert_transaction
    calls = {"n": 0}

    def flaky_insert(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("模拟第二行写入失败")
        return real_insert(*args, **kwargs)

    monkeypatch.setattr(tx_router, "insert_transaction", flaky_insert)

    with pytest.raises(RuntimeError):
        client.post(
            "/api/import/commit",
            json={"check_id": checked["check_id"], "client_request_id": "req-rollback-1"},
        )

    assert tx_count(client) == 0, "整批要么全写、要么一条都不留"
    batch = client.get(f"/api/import/batches/{checked['check_id']}").json()["batch"]
    assert batch["status"] == "checked", "失败的批次不能被记成已导入"


# ---------------------------------------------------------------- 8. 文件过期


def test_expired_file_cannot_be_committed(client):
    save_plan(client)
    rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "T-1"]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])
    import_store.clear_all()

    response = commit(client, checked["check_id"], "req-expired-01")
    assert response.status_code == 410
    assert "重新上传" in response.json()["detail"]
    assert tx_count(client) == 0


# ---------------------------------------------------------------- 9. 余额归属


def remaining_plan(client, opening_cents: int = 80000):
    return save_plan(
        client,
        mode="remaining",
        baseline_date="2025-09-20",
        include_baseline_day=False,
        opening_cents=opening_cents,
    )


def test_remaining_mode_suggests_ownership_and_only_deducts_after_baseline(client):
    remaining_plan(client)
    rows = [
        [datetime(2025, 9, 10, 12, 0), 30.0, "支出", "成功", "早于基线", "餐饮", "", "P-1"],
        [datetime(2025, 9, 20, 12, 0), 40.0, "支出", "成功", "基线当天", "餐饮", "", "P-2"],
        [datetime(2025, 9, 25, 12, 0), 50.0, "支出", "成功", "之后", "餐饮", "", "P-3"],
    ]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])
    ownership = {row["values"]["merchant"]: row["ownership"]["excluded"] for row in checked["summary"]["rows"]}
    assert ownership["早于基线"] == 1
    assert ownership["基线当天"] == 1
    assert ownership["之后"] == 0

    commit(client, checked["check_id"], "req-owner-0001")
    budget = budget_of(client)
    assert budget["totals"]["expense_cents"] == 5000, "只扣基线日之后的那一笔"
    assert budget["totals"]["spent_cents"] == 5000


def test_ownership_override_is_respected(client):
    remaining_plan(client)
    rows = [[datetime(2025, 9, 20, 12, 0), 30.0, "支出", "成功", "基线当天", "餐饮", "", "P-1"]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"], ownership=[{"row_no": 2, "excluded": 0}])
    commit(client, checked["check_id"], "req-owner-0002")
    assert budget_of(client)["totals"]["expense_cents"] == 3000

    row = client.get("/api/transactions").json()["items"][0]
    assert row["ownership_excluded"] == 0, "账单页要看得到这条人工判断"

    # 账单页手动改回"已含在余额里"
    patched = client.patch(f"/api/transactions/{row['id']}", json={"snapshot_excluded": 1})
    assert patched.status_code == 200
    assert patched.json()["item"]["ownership_excluded"] == 1
    assert budget_of(client)["totals"]["expense_cents"] == 0


def test_pre_baseline_row_cannot_be_forced_to_deduct(client):
    """基线日之前的消费已经包含在"当前剩余"里了，改归属也不该再扣一次。"""
    remaining_plan(client)
    rows = [[datetime(2025, 9, 10, 12, 0), 30.0, "支出", "成功", "早于基线", "餐饮", "", "P-9"]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"], ownership=[{"row_no": 2, "excluded": 0}])
    row = checked["summary"]["rows"][0]
    assert row["ownership"]["excluded"] == 1, "程序不接受「把基线日之前的消费再扣一次」"
    assert "基线日之前" in row["ownership"]["note"]

    commit(client, checked["check_id"], "req-owner-0009")
    assert budget_of(client)["totals"]["expense_cents"] == 0


def test_rebalancing_plan_resets_ownership_decisions(client):
    remaining_plan(client)
    rows = [[datetime(2025, 9, 20, 12, 0), 30.0, "支出", "成功", "基线当天", "餐饮", "", "P-1"]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"], ownership=[{"row_no": 2, "excluded": 0}])
    commit(client, checked["check_id"], "req-owner-0003")
    assert budget_of(client)["totals"]["expense_cents"] == 3000

    # 重新填一次余额（快照变了）→ 上一轮的人工判断不再套用到新快照
    remaining_plan(client, opening_cents=60000)
    budget = budget_of(client)
    assert budget["totals"]["expense_cents"] == 0, "换快照后旧判断必须失效，否则会跨口径污染"
    assert budget["totals"]["available_cents"] == 60000


# ---------------------------------------------------------------- 10. 方向与退款


def test_income_transfer_failed_closed_are_not_spent(client):
    save_plan(client)
    rows = [
        [datetime(2025, 9, 5, 12, 0), 100.0, "支出", "成功", "午饭", "餐饮", "", "D-1"],
        [datetime(2025, 9, 6, 12, 0), 30.0, "退款", "成功", "退午饭", "餐饮", "", "D-2"],
        [datetime(2025, 9, 7, 12, 0), 500.0, "收入", "成功", "生活费", "其他", "", "D-3"],
        [datetime(2025, 9, 8, 12, 0), 200.0, "转账", "成功", "转给室友", "其他", "", "D-4"],
        [datetime(2025, 9, 9, 12, 0), 50.0, "支出", "失败", "付款失败", "餐饮", "", "D-5"],
        [datetime(2025, 9, 10, 12, 0), 20.0, "支出", "已关闭", "订单关闭", "餐饮", "", "D-6"],
    ]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])
    assert checked["summary"]["totals"]["invalid"] == 0
    commit(client, checked["check_id"], "req-dir-0001")

    budget = budget_of(client)
    assert budget["totals"]["expense_cents"] == 10000
    assert budget["totals"]["refund_cents"] == 3000
    assert budget["totals"]["spent_cents"] == 7000, "退款抵掉同类别支出"
    assert budget["totals"]["ignored"]["failed"] == 1
    assert budget["totals"]["ignored"]["closed"] == 1
    assert budget["totals"]["ignored"]["transfer"] == 1
    assert budget["totals"]["ignored"]["income"] == 1


def test_refund_cannot_use_expense_after_it(client):
    save_plan(client)
    rows = [
        [datetime(2025, 9, 5, 12, 0), 100.0, "支出", "成功", "第一天", "餐饮", "", "R-1"],
        [datetime(2025, 9, 6, 12, 0), 500.0, "退款", "成功", "第二天退款", "餐饮", "", "R-2"],
        [datetime(2025, 9, 7, 12, 0), 1000.0, "支出", "成功", "第三天", "餐饮", "", "R-3"],
    ]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])
    commit(client, checked["check_id"], "req-refund-01")

    budget = budget_of(client)
    assert budget["totals"]["refund_cents"] == 10000, "只匹配退款日之前的支出"
    assert budget["totals"]["refund_unmatched_cents"] == 40000
    assert budget["totals"]["spent_cents"] == 100000


# ---------------------------------------------------------------- 11. 没有计划也能导入


def test_can_import_without_plan_then_plan_counts_it(client):
    rows = [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "", "N-1"]]
    data = upload_rows(client, rows)
    checked = check(client, data["file"]["file_id"])
    assert checked["summary"]["plan"] is None
    assert checked["summary"]["ownership"]["applies"] is False
    result = commit(client, checked["check_id"], "req-noplan-01").json()
    assert result["created"] == 1
    assert tx_count(client) == 1

    save_plan(client)
    assert budget_of(client)["totals"]["expense_cents"] == 1550


# ---------------------------------------------------------------- 收尾：清空与确认键撞车


def test_clear_bills_also_drops_import_batches(client):
    """清空账单后，导入批次要一起清掉，否则"重复导入"的判断会对着已删的行。"""
    save_plan(client)
    data = upload_rows(client, [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "食堂", "餐饮", "", "T-1"]])
    result = check(client, data["file"]["file_id"])
    assert commit(client, result["check_id"]).status_code == 200
    assert len(client.get("/api/import/batches").json()["items"]) == 1

    cleared = client.post("/api/data/clear", json={"scope": "bills", "confirm_text": "清空"})
    assert cleared.status_code == 200

    assert client.get("/api/import/batches").json()["items"] == []
    assert tx_count(client) == 0


def test_request_key_used_by_another_batch_is_rejected(client):
    """同一个确认键不能拿去确认第二批账单：要么 409，要么 500——但绝不能重复记账。"""
    save_plan(client)
    first = upload_rows(client, [[datetime(2025, 9, 5, 12, 0), 15.5, "支出", "成功", "食堂", "餐饮", "", "T-1"]])
    first_check = check(client, first["file"]["file_id"])
    assert commit(client, first_check["check_id"], "req-shared-0001").status_code == 200

    second = upload_rows(
        client,
        [[datetime(2025, 9, 6, 12, 0), 8.0, "支出", "成功", "超市", "日用", "", "T-2"]],
        filename="第二份.xlsx",
    )
    second_check = check(client, second["file"]["file_id"])
    response = commit(client, second_check["check_id"], "req-shared-0001")

    assert response.status_code == 409, response.text
    assert "已经" in response.json()["detail"]
    # 第二批没有写进去，账本里仍然只有第一笔
    assert tx_count(client) == 1
    batch = client.get(f"/api/import/batches/{second_check['check_id']}").json()["batch"]
    assert batch["status"] == "checked"

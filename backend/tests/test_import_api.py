"""导入接口的 HTTP 测试（阶段 2A）。

重点：上传 → 预览这条路走通，并且**一条账单都不会写进账本**。
"""

from __future__ import annotations

import io
from datetime import datetime

import pytest
from openpyxl import Workbook

HEADER = ["交易时间", "金额", "收支方向", "交易状态", "商户", "分类", "备注", "原始交易号"]


def xlsx_bytes(rows: list[list] | None = None) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "账单"
    sheet.append(HEADER)
    for row in rows or [
        [datetime(2025, 9, 1, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "午饭", "T-1"],
        [datetime(2025, 9, 2, 18, 30), 22.0, "支出", "成功", "外卖", "餐饮", "", "T-2"],
    ]:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def upload(client, filename: str = "账单.xlsx", data: bytes | None = None):
    return client.post(
        "/api/import/upload",
        files={
            "file": (
                filename,
                data if data is not None else xlsx_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


def mapping_payload(file_id: str, **overrides) -> dict:
    mapping = {
        "trade_date": 0,
        "amount": 1,
        "direction": 2,
        "status": 3,
        "merchant": 4,
        "category": 5,
        "note": 6,
        "external_id": 7,
    }
    mapping.update(overrides.pop("mapping", {}))
    payload = {
        "file_id": file_id,
        "sheet": "账单",
        "header_row": 1,
        "mapping": mapping,
        "defaults": {"direction": "", "status": "", "category": ""},
        "offset": 0,
        "limit": 100,
    }
    payload.update(overrides)
    return payload


def test_upload_returns_structure(client):
    response = upload(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["file"]["file_id"]
    assert body["file"]["sha256"]
    sheet = body["sheets"][0]
    assert sheet["header_row"] == 1
    assert sheet["mapping_suggestions"]["trade_date"] == 0
    assert sheet["mapping_suggestions"]["amount"] == 1
    assert sheet["columns"][0]["samples"]
    assert body["limits"]["supported"] == [".xlsx"]


def test_upload_rejects_wrong_format(client):
    response = upload(client, filename="账单.csv", data=b"a,b\n1,2\n")
    assert response.status_code == 400
    assert "只支持 .xlsx" in response.json()["detail"]


def test_upload_rejects_broken_file(client):
    response = upload(client, filename="账单.xlsx", data=b"broken")
    assert response.status_code == 400
    assert "不是有效的 .xlsx" in response.json()["detail"]


def test_preview_normalizes_rows_without_writing_ledger(client):
    file_id = upload(client).json()["file"]["file_id"]
    response = client.post("/api/import/preview", json=mapping_payload(file_id))
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["writes_ledger"] is False
    assert body["counts"]["importable"] == 2
    assert body["total_rows"] == 2
    first = body["rows"][0]
    assert first["row_no"] == 2
    assert first["values"]["amount_cents"] == 1550
    assert first["values"]["trade_date"] == "2025-09-01"

    # 预览之后账本里依然没有账单
    ledger = client.get("/api/transactions").json()
    assert ledger["total"] == 0


def test_preview_rejects_duplicate_column_mapping(client):
    file_id = upload(client).json()["file"]["file_id"]
    payload = mapping_payload(file_id, mapping={"amount": 0})
    response = client.post("/api/import/preview", json=payload)
    assert response.status_code == 422
    assert "不能同时映射" in response.json()["detail"]


def test_preview_unknown_file(client):
    response = client.post("/api/import/preview", json=mapping_payload("deadbeefdeadbeef"))
    assert response.status_code == 404
    assert "重新上传" in response.json()["detail"]


def test_preview_rejects_header_beyond_sheet(client):
    file_id = upload(client).json()["file"]["file_id"]
    payload = mapping_payload(file_id, header_row=50)
    response = client.post("/api/import/preview", json=payload)
    assert response.status_code == 400
    assert "没有内容" in response.json()["detail"]


def test_preview_missing_required_column(client):
    file_id = upload(client).json()["file"]["file_id"]
    payload = mapping_payload(file_id, mapping={"amount": None})
    body = client.post("/api/import/preview", json=payload).json()
    assert "金额" in body["missing_required"]
    assert body["counts"]["importable"] == 0


def test_preview_pagination(client):
    rows = [
        [datetime(2025, 9, day, 12, 0), 10.0 + day, "支出", "成功", "食堂", "餐饮", "", f"T-{day}"]
        for day in range(1, 8)
    ]
    file_id = upload(client, data=xlsx_bytes(rows)).json()["file"]["file_id"]
    first = client.post("/api/import/preview", json=mapping_payload(file_id, limit=3)).json()
    assert len(first["rows"]) == 3
    assert first["has_more"] is True

    second = client.post("/api/import/preview", json=mapping_payload(file_id, limit=3, offset=3)).json()
    assert second["rows"][0]["row_no"] == 5
    assert second["has_more"] is True

    third = client.post("/api/import/preview", json=mapping_payload(file_id, limit=3, offset=6)).json()
    assert third["has_more"] is False
    assert len(third["rows"]) == 1


def test_discard_removes_staged_file(client):
    file_id = upload(client).json()["file"]["file_id"]
    assert client.post("/api/import/discard", params={"file_id": file_id}).json()["removed"] is True
    assert client.post("/api/import/discard", params={"file_id": file_id}).json()["removed"] is False
    response = client.post("/api/import/preview", json=mapping_payload(file_id))
    assert response.status_code == 404


def test_samples_are_listed_and_downloadable(client):
    body = client.get("/api/import/samples").json()
    assert body["ok"] is True
    names = [item["name"] for item in body["items"]]
    assert any(name.startswith("模拟账单") for name in names)
    assert all(item["is_demo"] for item in body["items"])

    target = names[0]
    response = client.get(f"/api/import/samples/{target}")
    assert response.status_code == 200
    assert response.content[:2] == b"PK"
    assert "spreadsheet" in response.headers["content-type"]


def test_sample_download_rejects_path_traversal(client):
    response = client.get("/api/import/samples/..%2F..%2Fbackend%2Fapp%2Fconfig.py")
    assert response.status_code == 404


def test_status_reports_staging(client):
    upload(client)
    body = client.get("/api/import/status").json()
    assert body["count"] >= 1
    assert body["does_not_write_ledger"] is True
    assert body["files"][0]["filename"] == "账单.xlsx"


# --------------------------------------------------------------------------- #
# 复核意见第 4 条：手改表头行之后要重新取列名
# --------------------------------------------------------------------------- #


def two_row_header_xlsx() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "账单"
    sheet.append(["支付宝交易记录明细（导出时间 2025-10-01）", ""])
    sheet.append(["交易日期", "金额", "收支方向", "交易状态", "交易对方"])
    sheet.append([datetime(2025, 9, 3, 19, 0), 26.5, "支出", "成功", "洗衣房"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_columns_endpoint_rereads_columns_for_new_header_row(client):
    file_id = upload(client, data=two_row_header_xlsx()).json()["file"]["file_id"]

    body = client.post(
        "/api/import/columns",
        json={"file_id": file_id, "sheet": "账单", "header_row": 2},
    ).json()
    assert body["ok"] is True
    assert [column["name"] for column in body["columns"]] == [
        "交易日期",
        "金额",
        "收支方向",
        "交易状态",
        "交易对方",
    ]
    assert body["mapping_suggestions"]["trade_date"] == 0
    assert body["sample_rows"][0]["cells"][0] == "2025-09-03 19:00:00"


def test_columns_endpoint_reports_blank_header_row(client):
    file_id = upload(client, data=two_row_header_xlsx()).json()["file"]["file_id"]
    response = client.post(
        "/api/import/columns",
        json={"file_id": file_id, "sheet": "账单", "header_row": 99},
    )
    assert response.status_code == 400
    assert "行" in response.json()["detail"]


def test_columns_endpoint_rejects_unknown_file(client):
    response = client.post(
        "/api/import/columns",
        json={"file_id": "nope1234", "sheet": "账单", "header_row": 1},
    )
    assert response.status_code == 404
    assert "过期" in response.json()["detail"]


def test_wide_upload_is_rejected_with_clear_reason(client):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "账单"
    sheet.append([f"占位{index}" for index in range(70)])
    sheet.append([f"值{index}" for index in range(70)])
    buffer = io.BytesIO()
    workbook.save(buffer)
    response = upload(client, filename="宽表.xlsx", data=buffer.getvalue())
    assert response.status_code == 200
    sheet_info = response.json()["sheets"][0]
    assert sheet_info["too_wide"] is True
    assert sheet_info["columns"] == []

    file_id = response.json()["file"]["file_id"]
    preview = client.post("/api/import/preview", json=mapping_payload(file_id))
    assert preview.status_code == 400
    assert "上限" in preview.json()["detail"]

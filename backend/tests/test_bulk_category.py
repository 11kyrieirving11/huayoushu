"""阶段 2C：批量改分类（导入后处理一堆「其他」用）。"""

from __future__ import annotations


def add_tx(client, amount_cents=1000, category="其他", merchant="某商户"):
    response = client.post(
        "/api/transactions",
        json={
            "trade_date": "2026-10-05",
            "amount_cents": amount_cents,
            "direction": "expense",
            "status": "success",
            "merchant": merchant,
            "category": category,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["item"]["id"]


def test_bulk_category_updates_all_rows(client):
    first = add_tx(client, 1000)
    second = add_tx(client, 2000)
    response = client.post(
        "/api/transactions/bulk-category", json={"ids": [first, second], "category": "交通"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["updated"] == 2
    assert body["skipped"] == 0
    assert "2 笔" in body["message"]

    items = client.get("/api/transactions").json()["items"]
    assert {item["category"] for item in items} == {"交通"}
    # 批量改也算"你手动选的"，不能再算成没确认过
    assert {item["category_source"] for item in items} == {"user"}


def test_bulk_category_skips_missing_rows(client):
    keep = add_tx(client)
    response = client.post(
        "/api/transactions/bulk-category", json={"ids": [keep, 9999], "category": "学习"}
    )
    body = response.json()
    assert body["updated"] == 1
    assert body["skipped"] == 1
    assert "不存在" in body["message"]


def test_bulk_category_rejects_unknown_category(client):
    keep = add_tx(client)
    response = client.post(
        "/api/transactions/bulk-category", json={"ids": [keep], "category": "玄学"}
    )
    assert response.status_code == 422
    assert "分类" in response.json()["detail"]


def test_bulk_category_rejects_empty_selection(client):
    response = client.post("/api/transactions/bulk-category", json={"ids": [], "category": "交通"})
    assert response.status_code == 422


def test_bulk_category_404_when_nothing_exists(client):
    response = client.post(
        "/api/transactions/bulk-category", json={"ids": [12345], "category": "交通"}
    )
    assert response.status_code == 404
    assert "不存在" in response.json()["detail"]

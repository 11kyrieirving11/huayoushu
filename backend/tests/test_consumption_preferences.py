"""Per-user consumption-report switches and transaction-list transfer totals."""

from __future__ import annotations

from conftest import create_account


def _add(client, *, direction, nature, amount_cents, merchant):
    response = client.post(
        "/api/transactions",
        json={
            "trade_date": "2026-11-03",
            "amount_cents": amount_cents,
            "direction": direction,
            "status": "success",
            "merchant": merchant,
            "category": "其他",
            "nature": nature,
            "client_request_id": f"pref-{merchant}-{amount_cents}",
        },
    )
    assert response.status_code == 200, response.text


def test_consumption_preferences_control_stats_only(client):
    _add(client, direction="expense", nature="consumption", amount_cents=1000, merchant="日常消费")
    _add(client, direction="income", nature="other", amount_cents=8000, merchant="收入")
    _add(client, direction="income", nature="transfer", amount_cents=1000, merchant="收到转账")
    _add(client, direction="expense", nature="transfer", amount_cents=3000, merchant="转出")
    _add(client, direction="transfer", nature="transfer", amount_cents=2000, merchant="转账")

    default_prefs = client.get("/api/preferences/consumption").json()["preferences"]
    assert default_prefs == {"include_income": False, "include_transfer": False}
    before = client.get("/api/stats/summary").json()["summary"]
    assert before["totals"]["consumption_cents"] == 1000

    saved = client.put(
        "/api/preferences/consumption",
        json={"include_income": True, "include_transfer": True},
    )
    assert saved.status_code == 200
    after = client.get("/api/stats/summary").json()["summary"]
    assert after["totals"]["consumption_cents"] == 15000
    assert after["totals"]["included_income_cents"] == 9000
    assert after["totals"]["included_transfer_cents"] == 5000
    assert {row["category"] for row in after["by_category"]} == {"其他", "收入", "转账"}
    assert after["consumption_preferences"] == {"include_income": True, "include_transfer": True}

    # The raw ledger summary is unchanged by these reporting switches.
    assert client.get("/api/transactions?limit=20").json()["summary"]["expense"] == 4000


def test_consumption_preferences_are_isolated_per_account(client_test):
    create_account(client_test, username="alice")
    create_account(client_test, username="bob")

    assert client_test.get("/api/preferences/consumption").status_code == 401
    assert client_test.post("/api/auth/login", json={"username": "alice", "password": "Passw0rd!"}).status_code == 200
    assert client_test.put(
        "/api/preferences/consumption",
        json={"include_income": True, "include_transfer": False},
    ).status_code == 200
    client_test.post("/api/auth/logout")

    assert client_test.post("/api/auth/login", json={"username": "bob", "password": "Passw0rd!"}).status_code == 200
    assert client_test.get("/api/preferences/consumption").json()["preferences"] == {
        "include_income": False,
        "include_transfer": False,
    }


def test_transaction_summary_counts_transfers_recorded_as_expense_nature(client):
    _add(client, direction="expense", nature="transfer", amount_cents=2500, merchant="支出方向转账")
    _add(client, direction="transfer", nature="transfer", amount_cents=1200, merchant="转账方向记录")
    _add(client, direction="income", nature="transfer", amount_cents=1500, merchant="收到的转账")

    summary = client.get("/api/transactions?limit=20").json()["summary"]
    assert summary["transfer"] == 5200
    assert summary["income"] == 1500

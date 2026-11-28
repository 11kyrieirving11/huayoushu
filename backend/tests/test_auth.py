"""阶段 3A：邀请制账号、登录、用户数据隔离、删号。

这些用例全部在 test 环境下跑（`client_test` 夹具会把 config.ENV 切成 test），
所以所有财务接口都必须先登录。数据全部是虚构的，库在 tmp_path 里。
"""

from __future__ import annotations

import logging

import pytest

from app import db
from app.services import auth


def _admin(client):
    from conftest import create_account

    return create_account(client, username="boss", password="BossPass1!", role="admin")


def _invite(admin_id, **kwargs):
    with db.connect() as conn:
        return auth.create_invite(conn, created_by=admin_id, **kwargs)


def _register(client, code, username="alice", password="AlicePass1!"):
    return client.post(
        "/api/auth/register",
        json={"username": username, "password": password, "invite_code": code},
    )


# ---------------------------------------------------------------- 未登录一律拒绝


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/transactions"),
        ("get", "/api/overview"),
        ("get", "/api/plan"),
        ("get", "/api/purchases"),
        ("get", "/api/stats/summary"),
        ("get", "/api/preferences/consumption"),
        ("get", "/api/stats"),
        ("get", "/api/import/status"),
        ("get", "/api/import/batches"),
        ("post", "/api/data/clear"),
        ("post", "/api/data/demo"),
    ],
)
def test_every_financial_endpoint_requires_login(client_test, method, path):
    response = getattr(client_test, method)(path)
    assert response.status_code == 401, f"{path} 没登录也应该 401"
    assert "登录" in response.json()["detail"]


def test_health_and_me_are_public(client_test):
    assert client_test.get("/api/health").status_code == 200
    me = client_test.get("/api/auth/me")
    assert me.status_code == 200
    body = me.json()
    assert body["authenticated"] is False
    assert body["login_required"] is True
    assert body["registration"] == {"open": False, "invite_required": True}


# ---------------------------------------------------------------- 邀请码注册


def test_register_needs_a_valid_invite(client_test):
    _admin(client_test)
    # 没邀请码
    assert _register(client_test, "").status_code == 422 or _register(client_test, "").status_code == 400
    # 乱填邀请码
    bad = _register(client_test, "HYS-AAAA-BBBB-CCCC")
    assert bad.status_code == 400
    assert "邀请码" in bad.json()["detail"]


def test_register_with_invite_sets_session(client_test):
    admin = _admin(client_test)
    invite = _invite(admin["id"])
    response = _register(client_test, invite["code"])
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["user"]["username"] == "alice"
    assert "password" not in str(body)
    me = client_test.get("/api/auth/me").json()
    assert me["authenticated"] is True
    assert me["user"]["role"] == "user"

    # 注册成功后邀请码用掉一次，再用就没了
    again = _register(client_test, invite["code"], username="bob")
    assert again.status_code == 400
    assert "用完" in again.json()["detail"] or "邀请码" in again.json()["detail"]


def test_invite_can_be_revoked_and_expired(client_test):
    admin = _admin(client_test)
    revoked = _invite(admin["id"])
    with db.connect() as conn:
        auth.revoke_invite(conn, revoked["id"])
    assert _register(client_test, revoked["code"]).status_code == 400

    expired = _invite(admin["id"])
    with db.connect() as conn:
        conn.execute("UPDATE invites SET expires_at = ? WHERE id = ?", ("2000-01-01T00:00:00", expired["id"]))
    response = _register(client_test, expired["code"], username="bob")
    assert response.status_code == 400
    assert "过期" in response.json()["detail"]


def test_multi_use_invite_runs_out(client_test):
    admin = _admin(client_test)
    invite = _invite(admin["id"], max_uses=2)
    assert _register(client_test, invite["code"], username="alice").status_code == 201
    client_test.post("/api/auth/logout")
    assert _register(client_test, invite["code"], username="bob").status_code == 201
    client_test.post("/api/auth/logout")
    assert _register(client_test, invite["code"], username="carol").status_code == 400


# ---------------------------------------------------------------- 登录 / 限速 / 会话


def test_login_rejects_wrong_password_and_is_rate_limited(client_test):
    from conftest import create_account

    create_account(client_test, username="alice", password="AlicePass1!")
    for _ in range(5):
        assert client_test.post(
            "/api/auth/login", json={"username": "alice", "password": "wrong-pass"}
        ).status_code == 401
    blocked = client_test.post("/api/auth/login", json={"username": "alice", "password": "wrong-pass"})
    assert blocked.status_code == 429
    assert "15 分钟" in blocked.json()["detail"]


def test_login_logout_and_session_expiry(client_test):
    from conftest import create_account

    create_account(client_test, username="alice", password="AlicePass1!")
    ok = client_test.post("/api/auth/login", json={"username": "alice", "password": "AlicePass1!"})
    assert ok.status_code == 200
    assert client_test.get("/api/transactions").status_code == 200

    # 手工把会话改成已过期
    with db.connect() as conn:
        conn.execute("UPDATE user_sessions SET expires_at = ?", ("2000-01-01T00:00:00",))
    assert client_test.get("/api/transactions").status_code == 401

    client_test.post("/api/auth/login", json={"username": "alice", "password": "AlicePass1!"})
    assert client_test.post("/api/auth/logout").status_code == 200
    assert client_test.get("/api/transactions").status_code == 401


def test_login_response_and_logs_never_contain_secrets(client_test, caplog):
    from conftest import create_account

    create_account(client_test, username="alice", password="AlicePass1!")
    caplog.set_level(logging.DEBUG)
    response = client_test.post("/api/auth/login", json={"username": "alice", "password": "AlicePass1!"})
    assert response.status_code == 200
    text = response.text
    assert "AlicePass1!" not in text
    assert "token" not in text.lower()
    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "AlicePass1!" not in log_text


# ---------------------------------------------------------------- 用户隔离


def _login_as(client, username, password="Passw0rd!"):
    from conftest import create_account, login

    create_account(client, username=username, password=password)
    client.post("/api/auth/logout")
    login(client, username=username, password=password)
    return client


def test_two_users_cannot_see_or_touch_each_other(client_test):
    from conftest import create_account, login

    create_account(client_test, username="alice", password="AlicePass1!")
    login(client_test, username="alice", password="AlicePass1!")
    mine = client_test.post(
        "/api/transactions",
        json={
            "trade_date": "2026-10-01",
            "amount_cents": 1500,
            "direction": "expense",
            "status": "success",
            "merchant": "A 的食堂",
            "category": "餐饮",
        },
    )
    assert mine.status_code == 200, mine.text
    a_tx = mine.json()["item"]["id"]

    client_test.post("/api/auth/logout")
    create_account(client_test, username="bob", password="BobPass1!")
    login(client_test, username="bob", password="BobPass1!")
    theirs = client_test.post(
        "/api/transactions",
        json={
            "trade_date": "2026-10-02",
            "amount_cents": 9900,
            "direction": "expense",
            "status": "success",
            "merchant": "B 的书店",
            "category": "学习",
        },
    )
    b_tx = theirs.json()["item"]["id"]

    listed = client_test.get("/api/transactions").json()
    assert [item["id"] for item in listed["items"]] == [b_tx]
    assert listed["summary"]["expense"] == 9900

    # 改、删、批量改别人的记录：统一 404，不泄露是否存在
    assert client_test.patch(f"/api/transactions/{a_tx}", json={"merchant": "改别人的"}).status_code == 404
    assert client_test.delete(f"/api/transactions/{a_tx}").status_code == 404
    bulk = client_test.post("/api/transactions/bulk-category", json={"ids": [a_tx], "category": "交通"})
    assert bulk.status_code == 404

    # 统计口径也是各自的
    assert client_test.get("/api/overview").json()["totals"]["expense_cents"] == 9900
    assert client_test.get("/api/stats/summary").json()["summary"]["totals"]["consumption_cents"] == 9900

    # A 的数据还在，而且没被 B 改过
    client_test.post("/api/auth/logout")
    login(client_test, username="alice", password="AlicePass1!")
    a_list = client_test.get("/api/transactions").json()
    assert [item["id"] for item in a_list["items"]] == [a_tx]
    assert a_list["items"][0]["merchant"] == "A 的食堂"


def test_plan_and_budget_are_per_user(client_test):
    from conftest import create_account, login

    create_account(client_test, username="alice", password="AlicePass1!")
    login(client_test, username="alice", password="AlicePass1!")
    payload = {
        "mode": "total",
        "start_date": "2026-10-01",
        "end_date": "2026-10-31",
        "opening_cents": 200000,
        "savings_goal_cents": 0,
        "buffer_cents": 0,
        "focus_categories": [],
        "necessary": [],
        "category_budgets": [],
    }
    assert client_test.put("/api/plan", json=payload).status_code == 200
    assert client_test.get("/api/plan").json()["budget"]["has_plan"] is True

    client_test.post("/api/auth/logout")
    create_account(client_test, username="bob", password="BobPass1!")
    login(client_test, username="bob", password="BobPass1!")
    assert client_test.get("/api/plan").json()["budget"]["has_plan"] is False


def test_import_store_is_bound_to_uploader(client_test):
    from conftest import create_account, login

    from tests.test_import_api import upload

    create_account(client_test, username="alice", password="AlicePass1!")
    login(client_test, username="alice", password="AlicePass1!")
    uploaded = upload(client_test)
    assert uploaded.status_code == 200, uploaded.text
    file_id = uploaded.json()["file"]["file_id"]

    client_test.post("/api/auth/logout")
    create_account(client_test, username="bob", password="BobPass1!")
    login(client_test, username="bob", password="BobPass1!")
    # B 拿到 A 的 file_id 也用不了，而且看不出来这个 id 是否存在
    stolen = client_test.post(
        "/api/import/preview", json={"file_id": file_id, "sheet": "账单", "header_row": 1, "mapping": {}}
    )
    # 别人的暂存文件对 B 来说就是"不存在"：404/410 都行，但不能成功，也不能说明它是否存在
    assert stolen.status_code in (404, 410)
    assert "过期" in stolen.json()["detail"] or "找不到" in stolen.json()["detail"]


def test_admin_can_manage_invites_but_not_read_others_bills(client_test):
    from conftest import create_account, login

    create_account(client_test, username="alice", password="AlicePass1!")
    login(client_test, username="alice", password="AlicePass1!")
    client_test.post(
        "/api/transactions",
        json={
            "trade_date": "2026-10-03",
            "amount_cents": 4321,
            "direction": "expense",
            "status": "success",
            "merchant": "A 的奶茶",
            "category": "餐饮",
        },
    )
    client_test.post("/api/auth/logout")

    admin = create_account(client_test, username="boss", password="BossPass1!", role="admin")
    login(client_test, username="boss", password="BossPass1!")
    created = client_test.post("/api/admin/invites", json={"max_uses": 2, "valid_days": 3})
    assert created.status_code == 201
    code = created.json()["invite"]["code"]
    assert code.startswith("HYS-")
    listed = client_test.get("/api/admin/invites").json()["invites"]
    assert listed and "code_hash" not in str(listed)

    # 管理员看账单：只有自己的（这里一笔都没有），看不到 A 的
    assert client_test.get("/api/transactions").json()["items"] == []
    users = client_test.get("/api/admin/users").json().get("users") or client_test.get("/api/admin/users").json()["items"]
    assert {item["username"] for item in users} == {"alice", "boss"}
    assert "amount" not in str(users)

    invite_id = created.json()["invite"]["id"]
    assert client_test.post(f"/api/admin/invites/{invite_id}/revoke").status_code == 200


def test_normal_user_cannot_touch_admin_endpoints(client_test):
    from conftest import create_account, login

    create_account(client_test, username="alice", password="AlicePass1!")
    login(client_test, username="alice", password="AlicePass1!")
    assert client_test.get("/api/admin/invites").status_code == 403
    assert client_test.post("/api/admin/invites", json={}).status_code == 403
    assert client_test.get("/api/admin/users").status_code == 403


# ---------------------------------------------------------------- 删除与清理


def test_clear_data_only_affects_my_rows(client_test):
    from conftest import create_account, login

    create_account(client_test, username="alice", password="AlicePass1!")
    login(client_test, username="alice", password="AlicePass1!")
    client_test.post(
        "/api/transactions",
        json={
            "trade_date": "2026-10-04",
            "amount_cents": 1000,
            "direction": "expense",
            "status": "success",
            "merchant": "A",
            "category": "餐饮",
        },
    )
    client_test.post("/api/auth/logout")

    create_account(client_test, username="bob", password="BobPass1!")
    login(client_test, username="bob", password="BobPass1!")
    assert client_test.post("/api/data/clear", json={"scope": "all", "confirm_text": "清空"}).status_code == 200

    client_test.post("/api/auth/logout")
    login(client_test, username="alice", password="AlicePass1!")
    assert len(client_test.get("/api/transactions").json()["items"]) == 1


def test_delete_account_removes_only_my_data(client_test):
    from conftest import create_account, login

    create_account(client_test, username="alice", password="AlicePass1!")
    login(client_test, username="alice", password="AlicePass1!")
    client_test.post(
        "/api/transactions",
        json={
            "trade_date": "2026-10-05",
            "amount_cents": 2222,
            "direction": "expense",
            "status": "success",
            "merchant": "A",
            "category": "餐饮",
        },
    )
    client_test.post("/api/auth/logout")

    create_account(client_test, username="bob", password="BobPass1!")
    login(client_test, username="bob", password="BobPass1!")
    client_test.post(
        "/api/transactions",
        json={
            "trade_date": "2026-10-06",
            "amount_cents": 3333,
            "direction": "expense",
            "status": "success",
            "merchant": "B",
            "category": "交通",
        },
    )

    # 密码错 / 确认字错都要拒绝
    assert client_test.post(
        "/api/account/delete", json={"password": "wrong-one", "confirm_text": "删除"}
    ).status_code == 400
    assert client_test.post(
        "/api/account/delete", json={"password": "BobPass1!", "confirm_text": "删"}
    ).status_code == 422

    deleted = client_test.post(
        "/api/account/delete", json={"password": "BobPass1!", "confirm_text": "删除"}
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"]["transactions"] == 1
    assert client_test.get("/api/transactions").status_code == 401

    with db.connect() as conn:
        left = db.fetch_all(conn, "SELECT merchant FROM transactions")
    assert [row["merchant"] for row in left] == ["A"]
    with db.connect() as conn:
        users = [row["username"] for row in db.fetch_all(conn, "SELECT username FROM users")]
    assert users == ["alice"]

# ---------------------------------------------------------------- 伪装环境与伪造身份


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Env": "development"},
        {"X-HUAYOUSHU-ENV": "development"},
        {"X-User-Id": "1"},
        {"X-User": "4011030101"},
        {"X-Remote-User": "4011030101"},
        {"Authorization": "Bearer fake-token"},
    ],
)
def test_forged_headers_cannot_skip_login(client_test, headers):
    """伪造请求头不能绕过试用/测试环境的登录要求。

    阶段 3C 起，`X-User-Id`、`X-Env` 这类「看起来像身份」的头会被中间件直接挡掉
    （400），而不是先当匿名请求再回 401 —— 两种都拿不到数据，这里只断言「一定被拒绝」。
    """
    response = client_test.get("/api/transactions", headers=headers)
    assert response.status_code in (400, 401)
    if response.status_code == 401:
        assert "请先登录" in response.json()["detail"]
    else:
        assert "请求头" in response.json()["detail"]


def test_query_parameter_cannot_fake_environment(client_test):
    """URL 上带 env=development 也不能跳过登录。"""
    response = client_test.get("/api/transactions?env=development&user_id=1")
    assert response.status_code == 401


def test_client_supplied_user_id_is_ignored(client_test):
    """登录后传别人的 user_id 也不会改变作用域。"""
    from conftest import create_account, login

    alice = create_account(client_test, username="alice", password="AlicePass1!")
    create_account(client_test, username="bob", password="BobPass1!")
    login(client_test, "alice", "AlicePass1!")

    with db.connect() as conn:
        bob_id = db.fetch_one(conn, "SELECT id FROM users WHERE username = 'bob'")["id"]
    assert bob_id != alice["id"]

    response = client_test.get(f"/api/transactions?user_id={bob_id}")
    assert response.status_code == 200
    assert response.json()["total"] == 0

    created = client_test.post(
        "/api/transactions",
        json={
            "trade_date": "2026-10-02",
            "amount_cents": 1500,
            "direction": "expense",
            "status": "success",
            "merchant": "只属于 alice",
            "category": "餐饮",
            "user_id": bob_id,
        },
    )
    assert created.status_code in (200, 201)

    with db.connect() as conn:
        owners = {
            row["user_id"]
            for row in db.fetch_all(conn, "SELECT user_id FROM transactions WHERE merchant = '只属于 alice'")
        }
    assert owners == {alice["id"]}


def test_logged_in_user_cannot_read_others_batch_or_flag(client_test):
    """导入批次 id 与交易 id 都要按用户校验，猜 id 也没用。"""
    from conftest import create_account, login

    create_account(client_test, username="alice", password="AlicePass1!")
    create_account(client_test, username="bob", password="BobPass1!")
    login(client_test, "alice", "AlicePass1!")

    detail = client_test.get("/api/import/batches/1")
    assert detail.status_code == 404

    forged = client_test.get("/api/transactions/999999")
    assert forged.status_code in (404, 405)

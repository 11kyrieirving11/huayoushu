"""阶段 4 复核修复的回归测试。

这批用例不是把 `test_image_import.py` 再抄一遍，而是专门盯复核指出的七类问题：

A. **视觉模型 HTTP 协议**：用真实的 `httpx.Response` 对象（不是直接返回 dict），
   覆盖 200 / 非 JSON / 401 / 429 / 500 / 超时 / 连接失败 / 空 choices / 非法 content。
   老实现把 Response 原样返回，下游按 dict 读 `choices`，所以连 200 都会失败。
B. **图片发送同意**：未同意、同意过期、文字同意顶替、撤回、trial 账号 —— provider 调用数必须为 0。
C. **额度**：三张图算三次、失败也计次、服务总额上限、并发不超卖、重复 request_key 不重复计费。
D. **跨用户取消**：先鉴权后删除，别人的记录不能被别人删掉。
E. **混合平台**：一批里同时有支付宝和微信时明确拒绝，而不是静默投票。
F. **生命周期**：失败后可在 TTL 内重试、多图上传中途失败不留残骸、删号清空。
G. **迁移**：旧库补上同意相关列，业务字段原样保留。

三条硬约束和上一份测试一样：不发真实请求（`_post_vision` 被替换）、
不写真实库（`temp_db`）、不用真实截图（合成文件头）。
"""

from __future__ import annotations

import json
import sqlite3
import threading

import httpx
import pytest

from app import config, db
from app.services import ai_client, ai_service, image_import, image_ocr

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def isolated_uploads(tmp_path, monkeypatch, temp_db):
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads", raising=False)
    image_import._REGISTRY.clear()
    image_import._PREVIEWS.clear()
    yield
    image_import._REGISTRY.clear()
    image_import._PREVIEWS.clear()


@pytest.fixture()
def vision_http(monkeypatch):
    """替换**网络出口** `_post_vision`，返回真实 httpx.Response。

    这是和旧测试最大的区别：旧测试直接替换 `_call_vision` 返回 dict，
    等于把复核指出的那段协议处理整个跳过了。
    """

    class Fake:
        def __init__(self) -> None:
            self.calls: list[dict] = []
            self.response: object = _ok_response(_rows_payload())
            self.queue: list[object] = []  # 逐张返回不同响应时用

        def __call__(self, endpoint: str, headers: dict, payload: dict) -> object:
            self.calls.append({"endpoint": endpoint, "headers": headers, "payload": payload})
            response = self.queue.pop(0) if self.queue else self.response
            if isinstance(response, Exception):
                raise response
            return response

    fake = Fake()
    monkeypatch.setattr(config, "VISION_AI_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(config, "VISION_AI_MODEL", "fake-vision")
    monkeypatch.setattr(config, "VISION_AI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(image_ocr, "_post_vision", fake)
    return fake


def _rows_payload(rows: list[dict] | None = None, platform: str = "alipay") -> dict:
    default = [
        {
            "trade_time": "2026-10-20 12:30:00",
            "merchant": "三食堂",
            "product": "午饭",
            "amount_cents": 1550,
            "direction": "expense",
            "status": "success",
            "external_id": "",
            "category": "",
            "confidence": 0.9,
        }
    ]
    return {
        "platform": platform,
        "rows": default if rows is None else rows,
        "warnings": [],
    }


def _ok_response(payload: dict) -> httpx.Response:
    body = {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}
    return httpx.Response(200, json=body)


def grant_consent(user_id: int | None = None, *, version: str | None = None) -> None:
    with db.connect() as conn:
        ai_service.personas.set_pref(
            conn,
            user_id,
            screenshot_consent=True,
            screenshot_consent_version=(
                config.AI_SCREENSHOT_CONSENT_VERSION if version is None else version
            ),
        )


def grant_text_consent_only(user_id: int | None = None) -> None:
    """只给"文本建议"的同意，图片同意保持关闭。"""
    with db.connect() as conn:
        ai_service.personas.set_pref(
            conn,
            user_id,
            consent=True,
            consent_version=config.AI_CONSENT_VERSION,
            persona_id=None,
        )


def upload(client, count: int = 1, prefix: str = "shot") -> list[dict]:
    files = [(("files", (f"{prefix}{i}.png", PNG, "image/png"))) for i in range(count)]
    response = client.post("/api/import/images", files=files)
    assert response.status_code == 200, response.text
    return response.json()["images"]


def recognize(client, image_ids: list[str], *, key: str = "hardening-key-0001", platform: str = ""):
    return client.post(
        "/api/import/images/recognize",
        json={"image_ids": image_ids, "platform": platform, "request_key": key},
    )


def vision_logs() -> list[dict]:
    with db.connect() as conn:
        return db.fetch_all(
            conn,
            "SELECT * FROM ai_call_log WHERE kind = 'vision' ORDER BY id",
        )


def transactions() -> list[dict]:
    with db.connect() as conn:
        return db.fetch_all(conn, "SELECT * FROM transactions ORDER BY id")


# --------------------------------------------------------------------------- #
# A. 视觉模型 HTTP 协议
# --------------------------------------------------------------------------- #


def test_http_200_valid_response_is_parsed(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 200, response.text
    rows = response.json()["preview"]["rows"]
    assert len(rows) == 1
    assert rows[0]["values"]["amount_cents"] == 1550
    assert rows[0]["values"]["merchant"] == "三食堂"
    # 真的调了一次网络出口，而且是带图片的
    assert len(vision_http.calls) == 1
    assert "image_url" in json.dumps(vision_http.calls[0]["payload"], ensure_ascii=False)


def test_http_200_non_json_body_is_bad_json(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.Response(200, content=b"<html>oops</html>")

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    assert response.headers.get("X-Error-Code") == "bad_json"
    assert "JSON" in response.json()["detail"]
    assert transactions() == []


def test_http_401_maps_to_auth_error_without_leaking_secret(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.Response(
        401, json={"error": {"message": "Incorrect API key provided: sk-test-SECRET"}}
    )

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    assert response.headers.get("X-Error-Code") == "auth"
    body = response.text
    assert "SECRET" not in body
    assert "sk-" not in body
    assert "test-key-not-real" not in body
    # 服务商原始错误正文不能出现在返回里
    assert "Incorrect API key" not in body


def test_http_429_maps_to_rate_limit(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.Response(429, json={"error": "rate limited"})

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    assert response.headers.get("X-Error-Code") == "rate_limit"
    assert "限流" in response.json()["detail"]


def test_http_500_maps_to_server_error(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.Response(500, text="upstream exploded: internal-detail")

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    assert response.headers.get("X-Error-Code") == "server"
    assert "internal-detail" not in response.text


def test_timeout_maps_to_timeout(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.TimeoutException("timed out")

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    assert response.headers.get("X-Error-Code") == "timeout"
    assert "超时" in response.json()["detail"]


def test_connect_error_maps_to_network(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.ConnectError("no route to host")

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    assert response.headers.get("X-Error-Code") == "network"
    assert "连不上" in response.json()["detail"]


def test_empty_choices_maps_to_empty(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.Response(200, json={"choices": []})

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    assert response.headers.get("X-Error-Code") == "empty"


def test_invalid_content_maps_to_bad_json(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.Response(
        200, json={"choices": [{"message": {"content": "抱歉，我看不清这张图"}}]}
    )

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    assert response.headers.get("X-Error-Code") == "bad_json"


def test_vision_call_uses_vision_timeout_not_text_timeout(monkeypatch):
    """图片调用走 VISION_AI_TIMEOUT；文本调用继续走 TEXT_AI_TIMEOUT。"""
    seen: list[float] = []

    def fake_post(endpoint, headers, payload, *, timeout=None):
        seen.append(timeout)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr(ai_client, "_post_chat", fake_post)
    monkeypatch.setattr(config, "VISION_AI_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(config, "VISION_AI_MODEL", "v")
    monkeypatch.setattr(config, "VISION_AI_API_KEY", "k")
    monkeypatch.setattr(config, "VISION_AI_TIMEOUT", 42)
    monkeypatch.setattr(config, "TEXT_AI_TIMEOUT", 11)

    image_ocr._call_vision(PNG, "image/png")

    assert seen == [42]


# --------------------------------------------------------------------------- #
# B. 图片发送同意：未同意时一次都不发
# --------------------------------------------------------------------------- #


def test_without_consent_provider_is_never_called(client, vision_http):
    images = upload(client, 1)

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 403
    assert response.headers.get("X-Error-Code") == "screenshot_consent_required"
    assert vision_http.calls == []
    assert vision_logs() == []
    assert transactions() == []


def test_text_consent_does_not_open_image_consent(client, vision_http):
    grant_text_consent_only()
    images = upload(client, 1)

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 403
    assert response.headers.get("X-Error-Code") == "screenshot_consent_required"
    assert vision_http.calls == []


def test_outdated_consent_version_requires_reconfirmation(client, vision_http):
    grant_consent(version="2020-01-01")
    images = upload(client, 1)

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 403
    assert response.headers.get("X-Error-Code") == "screenshot_consent_outdated"
    assert vision_http.calls == []


def test_consent_endpoint_grants_and_withdraws(client, vision_http):
    images = upload(client, 1)

    granted = client.post("/api/import/images/consent", json={"agree": True})
    assert granted.status_code == 200
    assert granted.json()["consent"]["agreed"] is True

    ok = recognize(client, [images[0]["image_id"]], key="consent-then-recognize")
    assert ok.status_code == 200, ok.text
    assert len(vision_http.calls) == 1

    withdrawn = client.post("/api/import/images/consent", json={"agree": False})
    assert withdrawn.status_code == 200
    assert withdrawn.json()["consent"]["agreed"] is False

    images2 = upload(client, 1, prefix="after")
    blocked = recognize(client, [images2[0]["image_id"]], key="after-withdraw")
    assert blocked.status_code == 403
    assert len(vision_http.calls) == 1  # 撤回之后没有再发


def test_status_reports_consent_state_without_paths(client):
    body = client.get("/api/import/images/status").json()

    assert body["consent"]["agreed"] is False
    assert body["consent"]["version"] == config.AI_SCREENSHOT_CONSENT_VERSION
    text = json.dumps(body, ensure_ascii=False)
    assert "D:\\" not in text and "data/" not in text
    assert "test-key" not in text


def test_trial_user_consent_is_isolated(client_test, vision_http):
    """试用环境里 A 同意了，B 仍然得自己同意；A 的同意不能给别人用。"""
    from conftest import create_account, login

    alice = create_account(client_test, "alice")
    bob = create_account(client_test, "bob")

    login(client_test, "alice")
    grant_consent(alice["id"])
    alice_images = upload(client_test, 1, prefix="alice")
    ok = recognize(client_test, [alice_images[0]["image_id"]], key="alice-consent-ok")
    assert ok.status_code == 200, ok.text

    client_test.post("/api/auth/logout")
    login(client_test, "bob")
    bob_images = upload(client_test, 1, prefix="bob")
    blocked = recognize(client_test, [bob_images[0]["image_id"]], key="bob-no-consent")
    assert blocked.status_code == 403
    assert blocked.headers.get("X-Error-Code") == "screenshot_consent_required"


# --------------------------------------------------------------------------- #
# C. 额度：一张图一次、失败也计次、并发不超卖
# --------------------------------------------------------------------------- #


def test_three_images_count_three_calls(client, vision_http):
    grant_consent()
    images = upload(client, 3)

    response = recognize(client, [item["image_id"] for item in images])

    assert response.status_code == 200, response.text
    assert len(vision_http.calls) == 3
    logs = vision_logs()
    assert len(logs) == 3
    assert all(row["ok"] == 1 for row in logs)
    assert response.json()["usage"]["used"] == 3
    assert response.json()["usage"]["service_used"] == 3


def test_failed_calls_still_consume_quota(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    vision_http.response = httpx.Response(500, json={"error": "boom"})

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 502
    logs = vision_logs()
    assert len(logs) == 1
    assert logs[0]["ok"] == 0
    assert logs[0]["status"] == "server"

    after = client.get("/api/import/images/status").json()["quota"]
    assert after["used"] == 1


def test_service_limit_blocks_before_any_call(client, vision_http, monkeypatch):
    grant_consent()
    monkeypatch.setattr(config, "VISION_SERVICE_DAILY_LIMIT", 1)
    # 先让"服务额度"被别的调用占满（user_id 为 NULL 也算进服务总账）
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO ai_call_log (user_id, called_at, call_date, kind, purpose, ok, status,"
            " request_key, cache_hit) VALUES (NULL, ?, ?, 'vision', 'image_ocr', 1, 'ok', 'x', 0)",
            (db.now_iso(), db.today_str()),
        )
    images = upload(client, 1)

    response = recognize(client, [images[0]["image_id"]])

    assert response.status_code == 429
    assert response.headers.get("X-Error-Code") == "service_quota_exceeded"
    assert vision_http.calls == []


def test_concurrent_last_slot_does_not_oversell(client, monkeypatch):
    """只剩 1 次额度时，两个请求同时来，只能有一个成功。"""
    monkeypatch.setattr(config, "VISION_DAILY_LIMIT", 1)
    results: list[str] = []
    barrier = threading.Barrier(2)

    def worker(index: int) -> None:
        barrier.wait()
        try:
            image_import._begin_call(None, image_id=f"img-{index}", request_key=f"race-{index}")
            results.append("ok")
        except ai_service.AIError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(results) == ["ok", "quota_exceeded"]
    assert len([row for row in vision_logs() if row["cache_hit"] == 0]) == 1


def test_same_request_key_is_not_charged_twice(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    image_id = images[0]["image_id"]

    first = recognize(client, [image_id], key="dup-key-0001")
    second = recognize(client, [image_id], key="dup-key-0001")

    assert first.status_code == 200
    # 同一把钥匙连点：模型只被调一次、额度只扣一次
    assert len(vision_http.calls) == 1
    assert len(vision_logs()) == 1
    # 成功的图片识别完就删原图了，所以第二次只能告诉他"重新上传"，
    # 关键是**没有**再花一次钱。
    assert second.status_code == 400
    assert "过期" in second.json()["detail"] or "不存在" in second.json()["detail"]


def test_repeated_request_key_on_failed_image_does_not_recharge(client, vision_http):
    """失败时图片会保留，同一把钥匙再点应当明确回"这次处理过了"，而不是又调一次。"""
    grant_consent()
    images = upload(client, 1)
    image_id = images[0]["image_id"]
    vision_http.response = httpx.Response(500, json={"error": "boom"})

    first = recognize(client, [image_id], key="dup-fail-0001")
    second = recognize(client, [image_id], key="dup-fail-0001")

    assert first.status_code == 502
    assert second.status_code in (200, 400)
    assert len(vision_http.calls) == 1
    assert len(vision_logs()) == 1
    if second.status_code == 200:
        assert second.json()["files"][0]["status"] == "repeated"
    else:
        assert "已经处理" in second.json()["detail"]


def test_new_request_key_can_retry_after_failure(client, vision_http):
    grant_consent()
    images = upload(client, 1)
    image_id = images[0]["image_id"]

    vision_http.response = httpx.Response(500, json={"error": "boom"})
    failed = recognize(client, [image_id], key="retry-first-001")
    assert failed.status_code == 502

    vision_http.response = _ok_response(_rows_payload())
    retried = recognize(client, [image_id], key="retry-second-002")

    assert retried.status_code == 200, retried.text
    assert len(vision_http.calls) == 2
    assert len(vision_logs()) == 2
    # 失败那次的图片还在临时目录里（TTL 内可重试），成功之后才删掉
    assert transactions() == []


# --------------------------------------------------------------------------- #
# D/E. 跨用户取消、混合平台
# --------------------------------------------------------------------------- #


def test_cross_user_discard_does_not_touch_other_users_registry(client_test):
    from conftest import create_account, login

    alice = create_account(client_test, "alice")
    create_account(client_test, "bob")
    login(client_test, "alice")
    alice_images = upload(client_test, 1, prefix="alice")
    image_id = alice_images[0]["image_id"]
    client_test.post("/api/auth/logout")

    login(client_test, "bob")
    removed = client_test.request(
        "DELETE", "/api/import/images", json={"image_ids": [image_id]}
    ).json()["removed"]
    assert removed == 0
    # A 的记录还在：B 的取消不能把它从内存索引里删掉
    assert image_id in image_import._REGISTRY

    client_test.post("/api/auth/logout")
    login(client_test, "alice")
    grant_consent(alice["id"])


def test_mixed_platform_batch_is_rejected_instead_of_silently_voted(client, vision_http):
    grant_consent()
    images = upload(client, 2)
    vision_http.queue = [
        _ok_response(_rows_payload(platform="alipay")),
        _ok_response(_rows_payload(platform="wechat")),
    ]

    response = recognize(client, [item["image_id"] for item in images])

    assert response.status_code == 400
    assert "分开" in response.json()["detail"]
    assert transactions() == []


# --------------------------------------------------------------------------- #
# F. 生命周期
# --------------------------------------------------------------------------- #


def test_partial_upload_failure_leaves_no_orphan_files(client, tmp_path):
    files = [
        ("files", ("ok.png", PNG, "image/png")),
        ("files", ("huge.png", b"\x89PNG\r\n\x1a\n" + b"0" * (config.MAX_IMAGE_BYTES + 10), "image/png")),
    ]
    response = client.post("/api/import/images", files=files)

    assert response.status_code == 400
    assert image_import._REGISTRY == {}
    assert list((tmp_path / "uploads").rglob("*.png")) == []


def test_delete_user_files_clears_registry_and_previews(client):
    grant_consent()
    images = upload(client, 1)
    recognize(client, [images[0]["image_id"]], key="before-delete")

    removed = image_import.delete_user_files(None)

    assert removed >= 0
    assert image_import._REGISTRY == {}
    assert image_import._PREVIEWS == {}


def test_stale_running_call_is_settled_without_giving_quota_back(temp_db):
    """进程被杀留下的 running 记录：标成 interrupted，但额度不回退（保守）。"""
    with db.connect() as conn:
        used_before = image_import.quota_state(conn, None)["used"]
        conn.execute(
            "INSERT INTO ai_call_log"
            " (user_id, called_at, call_date, kind, purpose, ok, status, request_key, cache_hit)"
            " VALUES (NULL, datetime('now','localtime','-30 minutes'), ?, 'vision','image_ocr',0,'running','stale:img-1',0)",
            (db.today_str(),),
        )
        conn.commit()
        used_with_running = image_import.quota_state(conn, None)["used"]

    settled = image_import.settle_stale_running()

    with db.connect() as conn:
        row = conn.execute(
            "SELECT status, ok, error_kind FROM ai_call_log WHERE request_key = 'stale:img-1'"
        ).fetchone()
        used_after = image_import.quota_state(conn, None)["used"]

    assert settled >= 1
    assert row["status"] == "interrupted"
    assert row["ok"] == 0
    assert row["error_kind"] == "interrupted"
    # 标 interrupted 不等于把额度还回来：中断的那次算用掉了
    assert used_with_running == used_before + 1
    assert used_after == used_with_running


def test_fresh_running_call_is_not_settled(temp_db):
    """刚发起、还在跑的调用不能被误标成 interrupted。"""
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO ai_call_log"
            " (user_id, called_at, call_date, kind, purpose, ok, status, request_key, cache_hit)"
            " VALUES (NULL, datetime('now','localtime'), ?, 'vision','image_ocr',0,'running','fresh:img-1',0)",
            (db.today_str(),),
        )
        conn.commit()

    image_import.settle_stale_running()

    with db.connect() as conn:
        row = conn.execute(
            "SELECT status FROM ai_call_log WHERE request_key = 'fresh:img-1'"
        ).fetchone()

    assert row["status"] == "running"


# --------------------------------------------------------------------------- #
# G. 迁移：旧库补列、业务字段不变
# --------------------------------------------------------------------------- #


OLD_PREFS = """
CREATE TABLE user_ai_prefs (
    user_id INTEGER PRIMARY KEY,
    persona_id INTEGER,
    consent INTEGER NOT NULL DEFAULT 0,
    consent_at TEXT,
    consent_version TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
"""


def test_migration_adds_consent_columns_without_touching_business_rows(tmp_path):
    """模拟"用户手里是阶段 3B 的旧库"：建好完整库、塞进业务数据，
    再把阶段 4 新加的三列删掉（DROP COLUMN，等于回到旧版本），
    然后重新跑 init_db，确认新列补回来、业务字段一个都没变。"""
    path = tmp_path / "old.db"
    db.init_db(path)

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for column in ("screenshot_consent", "screenshot_consent_at", "screenshot_consent_version"):
        conn.execute(f"ALTER TABLE user_ai_prefs DROP COLUMN {column}")
    conn.execute(
        "INSERT INTO user_ai_prefs (user_id, consent, consent_version, updated_at)"
        " VALUES (1, 1, '2026-01-01', '2026-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO transactions (amount_cents, merchant, trade_date, direction, status,"
        " category, source, is_demo, created_at, updated_at)"
        " VALUES (1550, '三食堂', '2026-10-20', 'expense', 'success', '餐饮', 'screenshot', 0,"
        " '2026-10-20T10:00:00', '2026-10-20T10:00:00')"
    )
    conn.commit()
    before_cols = {row[1] for row in conn.execute("PRAGMA table_info(user_ai_prefs)")}
    assert "screenshot_consent" not in before_cols
    conn.close()

    db.init_db(path)  # 每次启动都会跑一遍迁移

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    columns = {row[1] for row in conn.execute("PRAGMA table_info(user_ai_prefs)")}
    assert {"screenshot_consent", "screenshot_consent_at", "screenshot_consent_version"} <= columns

    pref = dict(conn.execute("SELECT * FROM user_ai_prefs WHERE user_id = 1").fetchone())
    assert pref["consent"] == 1  # 老的文本同意没被动过
    assert pref["screenshot_consent"] == 0  # 新列默认"没同意过图片发送"

    row = dict(conn.execute("SELECT * FROM transactions WHERE id = 1").fetchone())
    assert row["amount_cents"] == 1550
    assert row["merchant"] == "三食堂"
    assert row["source"] == "screenshot"
    assert row["status"] == "success"
    conn.close()

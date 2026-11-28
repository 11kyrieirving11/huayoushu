"""阶段 4：消费截图识别的后端测试。

这里的测试全部满足三条硬约束：

1. **不发真实请求**：视觉模型的唯一出口 `image_ocr._call_vision` 在每个用例里都被替换掉；
2. **不写真实库**：都用 `tmp_path` 里的临时库（`temp_db` 夹具）；
3. **不碰真实截图**：测试用的是合成出来的 PNG/JPEG 字节，不是任何人的支付截图。
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from app import config, db
from app.services import ai_service, image_import, image_ocr

# 只要能过文件头检查就行：真实图片解码不是这一步的事
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def isolated_uploads(tmp_path, monkeypatch, temp_db):
    """把截图临时目录指到 tmp，别往真实的 data\\uploads 里写东西。"""
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads", raising=False)
    image_import._REGISTRY.clear()
    image_import._PREVIEWS.clear()
    # 阶段 4 复核后：识别前要先有**图片发送同意**。这里默认给上，
    # 同意本身的四条分支由 test_image_import_hardening.py 单独覆盖。
    with db.connect() as conn:
        ai_service.personas.set_pref(
            conn,
            None,
            screenshot_consent=True,
            screenshot_consent_version=config.AI_SCREENSHOT_CONSENT_VERSION,
        )
    yield
    image_import._REGISTRY.clear()
    image_import._PREVIEWS.clear()


@pytest.fixture()
def vision(monkeypatch):
    """把视觉模型换成本地假实现，并记下每次"调用"。"""

    calls: list[dict] = []

    class Fake:
        def __init__(self) -> None:
            self.content = json.dumps({"platform": "unknown", "rows": [], "warnings": []})
            self.calls = calls

        def __call__(self, data: bytes, mime: str) -> dict:
            self.calls.append({"data": data, "mime": mime})
            return {"choices": [{"message": {"content": self.content}}]}

    fake = Fake()
    monkeypatch.setattr(config, "VISION_AI_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(config, "VISION_AI_MODEL", "fake-vision")
    monkeypatch.setattr(config, "VISION_AI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(image_ocr, "_call_vision", fake)
    return fake


def set_rows(vision, rows: list[dict], platform: str = "alipay", warnings: list | None = None):
    vision.content = json.dumps(
        {"platform": platform, "rows": rows, "warnings": warnings or []}, ensure_ascii=False
    )


def upload(client, count: int = 1, name_prefix: str = "shot"):
    files = [
        ("files", (f"{name_prefix}{i}.png", PNG, "image/png")) for i in range(count)
    ]
    response = client.post("/api/import/images", files=files)
    assert response.status_code == 200, response.text
    return response.json()["images"]


def recognize(client, image_ids: list[str], platform: str = ""):
    return client.post(
        "/api/import/images/recognize",
        json={"image_ids": image_ids, "platform": platform, "request_key": "shot-recognize-0001"},
    )


def tx_count() -> int:
    with db.connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()
    return int(row["c"])


def good_row(**overrides) -> dict:
    row = {
        "trade_time": "2026-10-20 12:30:00",
        "merchant": "示例商户",
        "product": "示例商品",
        "amount_cents": 2500,
        "direction": "expense",
        "status": "success",
        "external_id": "T-1",
        "category": "",
        "confidence": 0.86,
        "issues": [],
    }
    row.update(overrides)
    return row


# --------------------------------------------------------------------------- #
# 1. 上传：类型 / 大小 / 数量
# --------------------------------------------------------------------------- #


def test_upload_accepts_png_and_jpeg(client, vision):
    images = upload(client, 2)
    assert len(images) == 2
    for item in images:
        # 只回 id 和元信息，绝不回磁盘路径
        assert set(item) >= {"image_id", "filename", "mime", "size_bytes", "sha256"}
        assert "path" not in item and "C:" not in json.dumps(item)


def test_upload_rejects_unsupported_format(client, vision):
    response = client.post(
        "/api/import/images",
        files=[("files", ("note.gif", b"GIF89a" + b"0" * 32, "image/gif"))],
    )
    assert response.status_code == 400
    assert "PNG" in response.text or "JPG" in response.text


def test_upload_rejects_empty_file(client, vision):
    response = client.post(
        "/api/import/images", files=[("files", ("empty.png", b"", "image/png"))]
    )
    assert response.status_code == 400


def test_upload_rejects_too_many_files(client, vision):
    response = client.post(
        "/api/import/images",
        files=[("files", (f"s{i}.png", PNG, "image/png")) for i in range(6)],
    )
    assert response.status_code == 400
    assert "张" in response.text


def test_upload_rejects_too_large(client, vision, monkeypatch):
    monkeypatch.setattr(config, "MAX_IMAGE_BYTES", 32)
    response = client.post(
        "/api/import/images", files=[("files", ("big.png", PNG, "image/png"))]
    )
    assert response.status_code == 400
    assert "MB" in response.text or "上限" in response.text


def test_upload_rejects_missing_files(client, vision):
    response = client.post("/api/import/images", files=[])
    assert response.status_code in (400, 422)


# --------------------------------------------------------------------------- #
# 2. 未配置模型：必须明确报错，不能装成功
# --------------------------------------------------------------------------- #


def test_status_reports_not_configured(client, monkeypatch):
    monkeypatch.setattr(config, "VISION_AI_BASE_URL", "")
    monkeypatch.setattr(config, "VISION_AI_MODEL", "")
    monkeypatch.setattr(config, "VISION_AI_API_KEY", "")
    body = client.get("/api/import/images/status").json()
    assert body["configured"] is False
    assert "未配置" in body["status_text"]
    assert "path" not in json.dumps(body)


def test_recognize_without_model_returns_503(client, monkeypatch):
    monkeypatch.setattr(config, "VISION_AI_BASE_URL", "")
    monkeypatch.setattr(config, "VISION_AI_MODEL", "")
    monkeypatch.setattr(config, "VISION_AI_API_KEY", "")
    images = upload(client, 1)
    response = recognize(client, [images[0]["image_id"]])
    assert response.status_code == 503
    # 文案由 ai_service.ensure_screenshot_consent 统一给（和状态接口一致）
    assert "图片识别模型" in response.text
    assert tx_count() == 0


# --------------------------------------------------------------------------- #
# 3. 识别：合法结果 / 非法 JSON / 空结果
# --------------------------------------------------------------------------- #


def test_recognize_returns_normalized_rows(client, vision):
    set_rows(vision, [good_row()])
    images = upload(client, 1)
    response = recognize(client, [images[0]["image_id"]])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["writes_ledger"] is False
    assert body["preview_id"]
    rows = body["preview"]["rows"]
    assert len(rows) == 1
    values = rows[0]["values"]
    assert values["amount_cents"] == 2500
    assert values["trade_date"] == "2026-10-20"
    assert values["direction"] == "expense"
    assert values["external_id"] == "T-1"
    assert rows[0]["action"] == "import"
    assert tx_count() == 0


def test_recognize_ignores_unknown_fields(client, vision):
    row = good_row()
    row["totally_new_field"] = {"nested": [1, 2, 3]}
    set_rows(vision, [row])
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    values = body["preview"]["rows"][0]["values"]
    assert "totally_new_field" not in values


def test_recognize_bad_json_returns_502(client, vision):
    vision.content = "抱歉，我看不清这张图"
    images = upload(client, 1)
    response = recognize(client, [images[0]["image_id"]])
    assert response.status_code == 502
    assert "JSON" in response.text or "识别" in response.text
    assert tx_count() == 0


def test_recognize_empty_rows_returns_502(client, vision):
    set_rows(vision, [])
    images = upload(client, 1)
    response = recognize(client, [images[0]["image_id"]])
    assert response.status_code == 502
    assert tx_count() == 0


def test_recognize_missing_required_fields_marks_needs_fix(client, vision):
    set_rows(vision, [{"merchant": "只剩商户", "confidence": 0.5}])
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    row = body["preview"]["rows"][0]
    assert row["action"] == "needs_fix"
    codes = {issue["code"] for issue in row["issues"]}
    assert {"amount_missing", "date_missing"} & codes
    # 日期缺失时不能拿今天顶上
    assert not row["values"]["trade_date"]


def test_recognize_invalid_amount_and_category(client, vision):
    set_rows(vision, [good_row(amount_cents="abc", category="火星消费")])
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    row = body["preview"]["rows"][0]
    assert row["action"] == "needs_fix"
    codes = {issue["code"] for issue in row["issues"]}
    assert "amount_invalid" in codes
    assert row["values"]["category"] in ("", "其他")


def test_recognize_invalid_direction_and_status(client, vision):
    set_rows(vision, [good_row(direction=" sideways ", status="maybe")])
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    row = body["preview"]["rows"][0]
    assert row["action"] == "needs_fix"
    codes = {issue["code"] for issue in row["issues"]}
    assert "direction_unknown" in codes or "direction_missing" in codes
    assert "status_unknown" in codes or "status_missing" in codes


# --------------------------------------------------------------------------- #
# 4. 平台：模型判断 / 用户覆盖 / 无法确认
# --------------------------------------------------------------------------- #


def test_platform_from_model(client, vision):
    set_rows(vision, [good_row()], platform="wechat")
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    assert body["platform"]["platform"] == "wechat"
    assert body["platform"]["source"] == "model"
    assert "模型识别" in body["platform"]["note"]


def test_user_choice_overrides_model(client, vision):
    set_rows(vision, [good_row()], platform="wechat")
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]], platform="alipay").json()
    assert body["platform"]["platform"] == "alipay"
    assert body["platform"]["source"] == "user"
    assert "用户选择" in body["platform"]["note"]


def test_unknown_platform_asks_user(client, vision):
    set_rows(vision, [good_row()], platform="")
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    assert body["platform"]["platform"] == "unknown"
    assert "无法确认" in body["platform"]["note"]


# --------------------------------------------------------------------------- #
# 5. 资金性质：退款 / 转账 / 红包不能被当成消费
# --------------------------------------------------------------------------- #


def test_refund_and_transfer_keep_their_nature(client, vision):
    set_rows(
        vision,
        [
            good_row(external_id="R-1", direction="refund", amount_cents=1200),
            good_row(external_id="T-2", direction="transfer", amount_cents=5000, category="餐饮"),
        ],
    )
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    rows = body["preview"]["rows"]
    natures = {row["values"]["external_id"]: row["values"]["nature"] for row in rows}
    assert natures["R-1"] == "refund"
    assert natures["T-2"] == "transfer"
    # 转账那行不该被归进消费分类
    transfer_row = next(row for row in rows if row["values"]["external_id"] == "T-2")
    assert transfer_row["values"]["category"] != "餐饮"


# --------------------------------------------------------------------------- #
# 6. 检查 / 提交：去重复用、原子写入、来源标记
# --------------------------------------------------------------------------- #


def _check(client, body, **overrides):
    payload = {
        "preview_id": body["preview_id"],
        "platform": body["platform"]["platform"],
        "edits": [],
        "excluded_rows": [],
        "include_rows": [],
        "ownership": [],
    }
    payload.update(overrides)
    return client.post("/api/import/images/check", json=payload)


def test_check_does_not_write_ledger(client, vision):
    set_rows(vision, [good_row()])
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    response = _check(client, body)
    assert response.status_code == 200, response.text
    checked = response.json()
    assert checked["writes_ledger"] is False
    assert checked["summary"]["totals"]["included"] == 1
    assert tx_count() == 0


def test_check_reuses_dedup_with_excel_rows(client, vision):
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO transactions (trade_date, amount_cents, direction, status,"
            " merchant, category, source, external_id, external_platform, user_id,"
            " created_at, updated_at)"
            " VALUES ('2026-10-20', 2500, 'expense', 'success', '示例商户', '其他',"
            " 'excel', 'T-1', 'alipay', NULL, '2026-10-20T10:00:00', '2026-10-20T10:00:00')"
        )
    set_rows(vision, [good_row()])
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    checked = _check(client, body).json()
    statuses = [row["status"] for row in checked["summary"]["rows"]]
    assert "duplicate" in statuses


def test_commit_writes_image_source_and_is_idempotent(client, vision):
    set_rows(vision, [good_row(external_id="IMG-1")])
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    check_id = _check(client, body).json()["check_id"]

    first = client.post(
        "/api/import/commit",
        json={"check_id": check_id, "client_request_id": "commit-image-0001"},
    )
    assert first.status_code == 200, first.text
    assert first.json()["created"] == 1
    assert tx_count() == 1

    with db.connect() as conn:
        row = conn.execute("SELECT source, external_platform FROM transactions").fetchone()
    # 批次层面记 image，transactions.source 用既有的 screenshot 取值（不重建表约束）
    assert row["source"] == "screenshot"
    assert row["external_platform"] in ("alipay", "unknown")

    second = client.post(
        "/api/import/commit",
        json={"check_id": check_id, "client_request_id": "commit-image-0001"},
    )
    assert second.status_code == 200
    assert second.json()["created"] == 0
    assert second.json()["duplicate_request"] is True
    assert tx_count() == 1


def test_failed_recognition_leaves_no_trace(client, vision):
    def boom(data: bytes, mime: str) -> dict:
        raise image_ocr.VisionFailed("图片识别超时了（模型一直没回应）。可以再试一次。", "timeout")

    images = upload(client, 1)
    vision_calls_before = len(vision.calls)
    original = image_ocr._call_vision
    image_ocr._call_vision = boom
    try:
        response = recognize(client, [images[0]["image_id"]])
    finally:
        image_ocr._call_vision = original
    assert response.status_code == 502
    assert "超时" in response.text
    assert tx_count() == 0
    assert len(vision.calls) == vision_calls_before
    with db.connect() as conn:
        memory = conn.execute("SELECT COUNT(*) AS c FROM category_memory").fetchone()
    assert int(memory["c"]) == 0


def test_recognize_respects_daily_quota(client, vision, monkeypatch):
    monkeypatch.setattr(config, "VISION_DAILY_LIMIT", 1)
    set_rows(vision, [good_row()])
    images = upload(client, 2)
    response = recognize(client, [images[0]["image_id"], images[1]["image_id"]])
    # 额度不足是 429（请求本身没毛病，是配额用完了），不是 400
    assert response.status_code == 429
    assert "次数" in response.text or "额度" in response.text
    assert tx_count() == 0


def test_forged_identity_header_is_rejected(client, vision):
    response = client.get(
        "/api/import/images/status", headers={"X-User-Id": "123"}
    )
    assert response.status_code == 400


def test_discard_removes_temporary_files(client, vision):
    images = upload(client, 2)
    removed = client.request(
        "DELETE",
        "/api/import/images",
        json={"image_ids": [images[0]["image_id"], images[1]["image_id"]]},
    )
    assert removed.status_code == 200
    assert removed.json()["removed"] == 2
    with pytest.raises(image_import.ImageImportError):
        image_import.get_record(images[0]["image_id"])


def test_expired_preview_cannot_be_checked(client, vision):
    set_rows(vision, [good_row()])
    images = upload(client, 1)
    body = recognize(client, [images[0]["image_id"]]).json()
    image_import.drop_preview(body["preview_id"])
    response = _check(client, body)
    assert response.status_code == 410
    assert "重新" in response.text


def test_health_and_status_never_leak_paths(client):
    health = client.get("/api/health").json()
    text = json.dumps(health, ensure_ascii=False)
    assert "C:" not in text and "D:" not in text
    assert "huayoushu.db" not in text


# --------------------------------------------------------------------------- #
# 7. 多用户隔离（trial 环境：必须登录）
# --------------------------------------------------------------------------- #


def test_two_users_cannot_touch_each_others_screenshots(client_test, vision):
    from conftest import create_account, login

    create_account(client_test, "alice")
    login(client_test, "alice")
    images = upload(client_test, 1, name_prefix="alice")
    client_test.post("/api/auth/logout")

    create_account(client_test, "bob")
    login(client_test, "bob")
    response = recognize(client_test, [images[0]["image_id"]])
    # 别人上传的 image_id 必须当作不存在：既不能识别，也不能借它写账
    assert response.status_code in (400, 404)
    assert tx_count() == 0


def test_unauthenticated_screenshot_access_is_rejected(client_test):
    response = client_test.get("/api/import/images/status")
    assert response.status_code in (401, 403)


def test_deleting_account_removes_screenshot_files(client_test, vision):
    from conftest import create_account, login

    create_account(client_test, "carol")
    login(client_test, "carol")
    images = upload(client_test, 1, name_prefix="carol")
    image_id = images[0]["image_id"]
    with db.connect() as conn:
        user = conn.execute("SELECT id FROM users WHERE username = 'carol'").fetchone()
    directory = image_import._user_dir(int(user["id"]), "pending")
    assert directory.exists()

    deleted = client_test.post(
        "/api/account/delete",
        json={"password": "Passw0rd!", "confirm_text": "删除"},
    )
    assert deleted.status_code == 200, deleted.text
    # 账号删掉之后，临时截图目录不该留下任何东西
    assert not directory.exists() or not any(directory.rglob("*"))

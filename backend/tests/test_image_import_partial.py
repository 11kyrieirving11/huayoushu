"""多图识别"部分失败"的回归测试（第三轮复核）。

复核复现的旧行为：
    三张图，第二张的临时文件被删（registry 还在）：
      第 1 张识别成功 → 原图与身份被清理；
      第 2 张 `read_bytes()` 失败 → 旧代码调用 `_release_pending()`，
        把**第 2、3 张**的预占一起退回（`reserved` → `cancelled`）；
      第 3 张 `_start_call()` 于是抛 `AIError(quota_released)` 并被原样抛出；
      整批失败 —— 第 1 张已经花掉额度，结果却拿不回来。

这里要守住的是编排层的三条不变式：

1. **单张读文件失败只退它自己的名额**，不影响还等着处理的其它图片；
2. **已经有成功结果时，任何单张错误都不能让整批异常退出**；
   失败的图要如实标状态（可重试 / 需重新上传 + 原因）；
3. **没发出请求的名额必须退回**（不泄漏），发出过的调用（成功或失败）照常计次。

全部用临时库、合成图片和 fake provider；不发真实请求、不碰真实上传目录。
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app import config, db
from app.services import ai_service, image_import, image_ocr

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64

ROW_TEMPLATE = {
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
    """只替换网络出口，逐张返回真实 `httpx.Response`。"""

    class Fake:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def __call__(self, endpoint: str, headers: dict, payload: dict) -> object:
            # 每张图用不同的商户名，便于断言"哪几张真的回来了"
            index = len(self.calls) + 1
            self.calls.append(endpoint)
            row = dict(ROW_TEMPLATE, merchant=f"商户{index}")
            body = {"choices": [{"message": {"content": json.dumps(
                {"platform": "alipay", "rows": [row], "warnings": []},
                ensure_ascii=False,
            )}}]}
            return httpx.Response(200, json=body)

    fake = Fake()
    monkeypatch.setattr(config, "VISION_AI_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(config, "VISION_AI_MODEL", "fake-vision")
    monkeypatch.setattr(config, "VISION_AI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(image_ocr, "_post_vision", fake)
    return fake


def grant_consent(user_id: int | None = None) -> None:
    with db.connect() as conn:
        ai_service.personas.set_pref(
            conn,
            user_id,
            screenshot_consent=True,
            screenshot_consent_version=config.AI_SCREENSHOT_CONSENT_VERSION,
        )


def upload(client, count: int) -> list[dict]:
    files = [("files", (f"shot{i}.png", PNG, "image/png")) for i in range(count)]
    response = client.post("/api/import/images", files=files)
    assert response.status_code == 200, response.text
    return response.json()["images"]


def recognize(client, image_ids: list[str], *, key: str = "partial-key-0001"):
    return client.post(
        "/api/import/images/recognize",
        json={"image_ids": image_ids, "platform": "", "request_key": key},
    )


def drop_file(image_id: str) -> Path:
    """删掉某张图的临时文件，但**保留 registry 记录**（复核的复现条件）。"""
    record = image_import.get_record(image_id, None)
    path = Path(record["path"])
    assert path.exists(), path
    path.unlink()
    return path


def vision_logs() -> list[dict]:
    with db.connect() as conn:
        return db.fetch_all(
            conn,
            "SELECT * FROM ai_call_log WHERE kind = 'vision' ORDER BY id",
        )


def unused_reservations() -> list[dict]:
    return [row for row in vision_logs() if row["status"] == "reserved"]


def used_quota() -> int:
    """和额度统计同口径：未取消的 vision 调用条数。"""
    with db.connect() as conn:
        return image_import.quota_state(conn, None)["used"]


# --------------------------------------------------------------------------- #
# 一、单张文件缺失不得牵连其它图片
# --------------------------------------------------------------------------- #


def test_middle_file_missing_keeps_first_and_third(client, vision_http):
    """三张图，中间那张文件没了：第 1、3 张正常返回，第 2 张报清楚原因。"""
    grant_consent()
    images = upload(client, 3)
    drop_file(images[1]["image_id"])

    response = recognize(client, [item["image_id"] for item in images])

    assert response.status_code == 200, response.text
    body = response.json()
    preview = body["preview"]

    # 第 1、3 张的结果都在（各 1 行）
    merchants = [row["values"]["merchant"] for row in preview["rows"]]
    assert merchants == ["商户1", "商户2"], merchants

    # 第 2 张如实标失败、说明原因、不需要重试（文件已经没了）
    files = {item["image_id"]: item for item in body["files"]}
    failed = files[images[1]["image_id"]]
    assert failed["status"] == "failed"
    assert failed["retryable"] is False
    assert failed["error"]

    # provider 只调了 2 次（缺文件那张根本没发出去），额度也只算 2 次
    assert len(vision_http.calls) == 2
    assert used_quota() == 2
    assert unused_reservations() == []


def test_first_file_missing_still_processes_the_rest(client, vision_http):
    grant_consent()
    images = upload(client, 3)
    drop_file(images[0]["image_id"])

    response = recognize(client, [item["image_id"] for item in images])

    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["values"]["merchant"] for row in body["preview"]["rows"]] == ["商户1", "商户2"]
    files = {item["image_id"]: item for item in body["files"]}
    assert files[images[0]["image_id"]]["status"] == "failed"
    assert len(vision_http.calls) == 2
    assert used_quota() == 2


def test_last_file_missing_keeps_earlier_results(client, vision_http):
    grant_consent()
    images = upload(client, 3)
    drop_file(images[2]["image_id"])

    response = recognize(client, [item["image_id"] for item in images])

    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["values"]["merchant"] for row in body["preview"]["rows"]] == ["商户1", "商户2"]
    assert len(vision_http.calls) == 2
    assert used_quota() == 2
    assert unused_reservations() == []


def test_all_files_missing_calls_provider_zero_times(client, vision_http):
    """全都没文件：一次都不该发出去，也不该留下占着额度的预占。"""
    grant_consent()
    images = upload(client, 3)
    for item in images:
        drop_file(item["image_id"])

    response = recognize(client, [item["image_id"] for item in images])

    assert response.status_code in (400, 502), response.text
    detail = response.json()["detail"]
    assert "截图" in detail
    assert len(vision_http.calls) == 0
    assert unused_reservations() == []
    assert used_quota() == 0
    # 预占记录保留为 cancelled（可追溯），但一律不计次
    statuses = {item["status"] for item in vision_logs()}
    assert statuses <= {"cancelled"}, statuses


# --------------------------------------------------------------------------- #
# 二、后续名额意外失效时，成功结果不能丢
# --------------------------------------------------------------------------- #


def test_slot_unavailable_midway_keeps_successful_results(client, vision_http, monkeypatch):
    """第 3 张开始时名额已不可用：前两张的结果仍要能拿到，且不重复调用成功的图。"""
    grant_consent()
    images = upload(client, 3)

    real_start = image_import._start_call
    seen: list[int] = []

    def flaky_start(log_id: int) -> None:
        seen.append(log_id)
        if len(seen) == 3:
            raise ai_service.AIError("quota_released", "这次调用的名额已经不能用了，请重新识别。", status=409)
        real_start(log_id)

    monkeypatch.setattr(image_import, "_start_call", flaky_start)

    response = recognize(client, [item["image_id"] for item in images])

    assert response.status_code == 200, response.text
    body = response.json()
    # 前两张的识别结果保留
    assert [row["values"]["merchant"] for row in body["preview"]["rows"]] == ["商户1", "商户2"]
    files = {item["image_id"]: item for item in body["files"]}
    broken = files[images[2]["image_id"]]
    assert broken["status"] == "failed"
    assert broken["retryable"] is True
    assert "名额" in broken["error"]
    # 只发了 2 次请求；成功的那两张不会被再调一次
    assert len(vision_http.calls) == 2
    assert unused_reservations() == []


# --------------------------------------------------------------------------- #
# 三、接口级：部分成功拿到的 preview_id 必须真的能用于检查
# --------------------------------------------------------------------------- #


def test_partial_success_preview_id_is_usable_for_check(client, vision_http):
    """不能只断言服务函数返回的 rows：要证明 HTTP 响应里的 preview_id 能继续用。"""
    grant_consent()
    images = upload(client, 3)
    drop_file(images[1]["image_id"])

    response = recognize(client, [item["image_id"] for item in images])
    assert response.status_code == 200, response.text
    body = response.json()
    preview_id = body["preview_id"]
    assert preview_id

    check = client.post(
        "/api/import/images/check",
        json={"preview_id": preview_id, "platform": body["platform"]["platform"] or "alipay"},
    )
    assert check.status_code == 200, check.text
    checked = check.json()
    # 两张识别成功的图 → 两行进了检查流程，说明 preview_id 真的可用
    assert checked["summary"]["totals"]["rows"] == 2, check.text
    assert checked["summary"]["totals"]["new"] == 2, check.text
    assert checked["check_id"] >= 1
    # 这一批里第 3 张（缺文件的那张）不该凭空变成一行
    assert checked["summary"]["source"] == "image"


def test_partial_success_can_be_committed_end_to_end(client, vision_http):
    """部分成功的那批能一路走到确认导入，账本里就是识别成功的那两笔。"""
    grant_consent()
    images = upload(client, 3)
    drop_file(images[0]["image_id"])

    response = recognize(client, [item["image_id"] for item in images], key="partial-key-commit")
    assert response.status_code == 200, response.text
    body = response.json()

    check = client.post(
        "/api/import/images/check",
        json={"preview_id": body["preview_id"], "platform": "alipay"},
    )
    assert check.status_code == 200, check.text
    checked = check.json()

    commit = client.post(
        "/api/import/commit",
        json={"check_id": checked["check_id"], "client_request_id": "partial-commit-request"},
    )
    assert commit.status_code == 200, commit.text
    saved = commit.json()
    assert saved["ok"] is True, commit.text
    assert saved["new_count"] == 2, commit.text

    with db.connect() as conn:
        rows = db.fetch_all(conn, "SELECT amount_cents FROM transactions ORDER BY id")
    assert [row["amount_cents"] for row in rows] == [1550, 1550]

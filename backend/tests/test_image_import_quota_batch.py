"""第二轮复核：整批额度预占 + 过期状态时间格式。

这两组用例都是先**能抓住旧实现的错**，再去修：

H. 整批额度预占
   旧实现逐张 `_begin_call`：第一张已经花掉额度、删了原图，第二张才发现额度不够，
   整批抛错、第一张的结果也跟着丢——付了钱没拿到东西。
   现在先整批 `_reserve_batch`，不够就整批拒绝，provider 一次都不调，图片原样可用。

I. 过期状态清理
   旧实现用文本比较 `called_at <= datetime('now','localtime', ...)`，
   而 `called_at` 存的是 `db.now_iso()` 的 ISO 格式（带 `T`、带微秒）。
   字符串比大小会把 `2026-10-28T19:00:00.123456` 判成大于 `2026-10-28 19:00:00`，
   结果一条都清不掉。现在用 `julianday(replace(substr(...)))` 归一化后比较。

约束和上一份测试一样：不发真实请求、不写真实库、不用真实截图。
"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta

import httpx
import pytest

from app import config, db
from app.services import ai_service, image_import

from test_image_import_hardening import (  # noqa: F401  复用夹具与合成数据
    PNG,
    grant_consent,
    isolated_uploads,
    recognize,
    upload,
    vision_http,
    vision_logs,
)

def _iso(minutes_ago: int = 0, *, hours_ago: int = 0, days_ago: int = 0) -> str:
    moment = datetime.now() - timedelta(
        minutes=minutes_ago, hours=hours_ago, days=days_ago
    )
    return moment.isoformat(timespec="microseconds")


def _insert_log(
    *,
    called_at: str,
    status: str,
    key: str,
    call_date: str | None = None,
    user_id: int | None = None,
) -> int:
    with db.connect() as conn:
        cursor = conn.execute(
            "INSERT INTO ai_call_log"
            " (user_id, called_at, call_date, kind, purpose, ok, status, request_key, cache_hit)"
            " VALUES (?,?,?,'vision','image_ocr',0,?,?,0)",
            (user_id, called_at, call_date or db.today_str(), status, key),
        )
        conn.commit()
        return int(cursor.lastrowid)


def _status_of(key: str) -> str:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT status FROM ai_call_log WHERE request_key = ?", (key,)
        ).fetchone()
    return row["status"] if row else ""


def _used() -> int:
    with db.connect() as conn:
        return int(image_import.quota_state(conn, None)["used"])


# --------------------------------------------------------------------------- #
# H. 整批额度预占
# --------------------------------------------------------------------------- #


def test_batch_quota_shortage_rejects_before_any_call(client, vision_http, monkeypatch):
    """只剩 1 次额度、选 2 张：整批在调用前拒绝，不能先花掉一张再报错。"""
    monkeypatch.setattr(config, "VISION_DAILY_LIMIT", 1)
    grant_consent()
    images = upload(client, 2)
    ids = [item["image_id"] for item in images]

    response = recognize(client, ids, key="batch-short-0001")

    assert response.status_code == 429, response.text
    assert response.headers.get("X-Error-Code") == "quota_exceeded"
    # provider 一次都没调，也没有"算数"的调用记录
    assert vision_http.calls == []
    assert _used() == 0
    # 两张图都还在：身份没丢、原图没被删，额度够了还能继续用
    for image_id in ids:
        record = image_import.get_record(image_id, None)
        assert record is not None
        assert image_import.read_bytes(record)[:8] == PNG[:8]


def test_rejected_batch_images_stay_usable_when_quota_returns(
    client, vision_http, monkeypatch
):
    monkeypatch.setattr(config, "VISION_DAILY_LIMIT", 1)
    grant_consent()
    images = upload(client, 2)
    ids = [item["image_id"] for item in images]
    assert recognize(client, ids, key="batch-short-0002").status_code == 429

    monkeypatch.setattr(config, "VISION_DAILY_LIMIT", 5)
    second = recognize(client, [ids[1]], key="batch-after-0002")

    assert second.status_code == 200, second.text
    assert len(vision_http.calls) == 1
    assert _used() == 1


def test_service_quota_shortage_rejects_whole_batch(
    client, vision_http, monkeypatch
):
    monkeypatch.setattr(config, "VISION_SERVICE_DAILY_LIMIT", 1)
    grant_consent()
    images = upload(client, 2)

    response = recognize(
        client, [item["image_id"] for item in images], key="batch-service-01"
    )

    assert response.status_code == 429
    assert response.headers.get("X-Error-Code") == "service_quota_exceeded"
    assert vision_http.calls == []
    assert _used() == 0


def test_partial_success_keeps_successful_rows(client, vision_http):
    """一张成功、一张 500：成功那张的行必须留在返回结果里，不能整批丢。"""
    grant_consent()
    images = upload(client, 2)
    vision_http.queue = [
        httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "platform": "alipay",
                                    "rows": [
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
                                    ],
                                    "warnings": [],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        ),
        httpx.Response(500, json={"error": "boom"}),
    ]

    response = recognize(
        client, [item["image_id"] for item in images], key="batch-partial-01"
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["preview"]["rows"]) == 1
    statuses = sorted(item["status"] for item in body["files"])
    assert statuses == ["failed", "ok"]
    assert len(vision_http.calls) == 2  # 两张都真的发出去了，都计次
    assert _used() == 2


def test_concurrent_batches_do_not_oversell_last_slot(client, monkeypatch):
    """只剩 1 次额度时两个批次同时来：只有一个能预占到，另一个拿到 429。"""
    monkeypatch.setattr(config, "VISION_DAILY_LIMIT", 1)
    results: list[str] = []
    barrier = threading.Barrier(2)

    def worker(index: int) -> None:
        barrier.wait()
        try:
            image_import._reserve_batch(None, [f"img-race-{index}"], f"race-batch-{index}")
            results.append("ok")
        except ai_service.AIError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(results) == ["ok", "quota_exceeded"]
    assert _used() == 1


def test_reserve_batch_is_idempotent_per_request_key(temp_db):
    """同一把 request_key 再来一次：不重复预占、不重复计费。"""
    first = image_import._reserve_batch(None, ["img-a", "img-b"], "dup-batch-01")
    second = image_import._reserve_batch(None, ["img-a", "img-b"], "dup-batch-01")

    assert [item["repeated"] for item in first] == [False, False]
    assert [item["repeated"] for item in second] == [True, True]
    assert [item["log_id"] for item in second] == [item["log_id"] for item in first]
    assert _used() == 2


def test_released_reservation_does_not_consume_quota(temp_db):
    """预占了但一次都没发出去：退回 cancelled，且不计次。"""
    plan = image_import._reserve_batch(None, ["img-c", "img-d"], "release-batch-01")
    assert _used() == 2  # 预占期间占坑，否则并发会超卖

    released = image_import._release_reservations([item["log_id"] for item in plan])

    assert released == 2
    assert _used() == 0
    for item in plan:
        assert _status_of(f"release-batch-01:{item['image_id']}") == "cancelled"


# --------------------------------------------------------------------------- #
# I. 过期状态清理（真实 ISO 时间格式）
# --------------------------------------------------------------------------- #


def test_stale_running_with_real_iso_timestamp_is_settled(temp_db):
    """复现复核问题：`db.now_iso()` 的格式带 T 和微秒，旧实现一条都清不掉。"""
    stamp = _iso(minutes_ago=10)
    assert "T" in stamp  # 和 db.now_iso() 同一种格式
    _insert_log(called_at=stamp, status="running", key="iso-stale-01")

    settled = image_import.settle_stale_running()

    assert settled >= 1
    assert _status_of("iso-stale-01") == "interrupted"
    # 已经发出去的调用不返还额度
    assert _used() == 1


def test_legacy_space_timestamp_is_also_settled(temp_db):
    """历史记录里空格分隔的老格式也要能清掉，不能只认新格式。"""
    stamp = (datetime.now() - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    assert "T" not in stamp
    _insert_log(called_at=stamp, status="running", key="legacy-stale-01")

    assert image_import.settle_stale_running() >= 1
    assert _status_of("legacy-stale-01") == "interrupted"


def test_fresh_iso_running_is_not_settled(temp_db):
    _insert_log(called_at=_iso(), status="running", key="iso-fresh-01")

    image_import.settle_stale_running()

    assert _status_of("iso-fresh-01") == "running"


def test_stale_running_from_previous_day_is_settled(temp_db):
    """跨天的残留也要清，但不影响今天的额度日期口径。"""
    _insert_log(
        called_at=_iso(hours_ago=26),
        status="running",
        key="cross-day-stale-01",
        call_date=(date.today() - timedelta(days=1)).isoformat(),
    )

    assert image_import.settle_stale_running() >= 1
    assert _status_of("cross-day-stale-01") == "interrupted"
    assert _used() == 0  # 昨天那次不算今天的


def test_stale_reservation_is_cancelled_and_not_counted(temp_db):
    """预占之后进程就没了：一次都没发出去，应当退回 cancelled 且不计次。"""
    _insert_log(called_at=_iso(minutes_ago=15), status="reserved", key="iso-reserved-01")
    assert _used() == 1

    settled = image_import.settle_stale_running()

    assert settled >= 1
    assert _status_of("iso-reserved-01") == "cancelled"
    assert _used() == 0

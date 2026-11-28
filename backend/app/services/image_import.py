"""截图导入的「文件生命周期 + 识别编排」。

和 Excel 导入的分工：
- 这里只负责：校验图片、暂存到磁盘的临时目录、调模型、把结果整理成「预览行」。
- 真正的检查、去重、冲突、余额归属、预算影响、原子写入，全部复用
  `import_commit.build_check_from_preview()` / `commit()`——不另造一套账本逻辑。

隐私：
- 原图默认只放临时目录（`UPLOAD_DIR/screenshots/u<id>/pending/`），
  识别完按配置删除或挪到 `processed/`；失败挪到 `failed/`。
- 绝对路径只在本模块内部用，**不返回给前端**，也不写进日志。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .. import config, db
from . import ai_service, category_memory, image_ocr

PENDING = "pending"
PROCESSED = "processed"
FAILED = "failed"

STATUS_LABELS = {
    "ok": "已识别",
    "empty": "这张图里没找到交易",
    "failed": "识别失败",
}


class ImageImportError(ValueError):
    """截图导入过程中可以直接告诉用户的错误。"""


# ------------------------------------------------------------------ 暂存区（内存 + 磁盘）

# image_id -> 记录。故意只放内存：后端重启后，用户重新上传一次就行，
# 不需要为了"恢复上次上传"而长期保存原始截图。
_REGISTRY: dict[str, dict[str, Any]] = {}
_MAX_FILES = 40  # 一个进程里最多同时记多少张（多用户时按用户分目录）


def _user_dir(user_id: int | None, bucket: str = PENDING) -> Path:
    return config.screenshot_root() / f"u{int(user_id or 0)}" / bucket


def _sweep() -> None:
    now = time.time()
    for image_id, record in list(_REGISTRY.items()):
        if record["expires_at"] <= now:
            _REGISTRY.pop(image_id, None)
            _unlink_quietly(record.get("path"))


def _unlink_quietly(path: str | Path | None) -> None:
    if not path:
        return
    try:
        Path(path).unlink()
    except OSError:
        pass


def _trim() -> None:
    if len(_REGISTRY) <= _MAX_FILES:
        return
    oldest = sorted(_REGISTRY.items(), key=lambda pair: pair[1]["created_at"])
    for image_id, record in oldest[: len(_REGISTRY) - _MAX_FILES]:
        _REGISTRY.pop(image_id, None)
        _unlink_quietly(record.get("path"))


def save_upload(data: bytes, filename: str, user_id: int | None = None) -> dict[str, Any]:
    """校验并暂存一张截图，返回给前端的安全信息（不含路径）。"""
    _sweep()
    mime = image_ocr.check_image(data, filename)
    if len(_REGISTRY) >= config.MAX_SCREENSHOTS_PER_BATCH * 4:
        raise ImageImportError("待处理的截图太多了，先取消几张，或者等它们过期。")

    ext = image_ocr.ALLOWED_MIME[mime]
    token = secrets.token_hex(8)
    folder = _user_dir(user_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{token}.{ext}"
    path.write_bytes(data)

    record = {
        "image_id": token,
        "filename": (filename or f"screenshot.{ext}")[:80],
        "mime": mime,
        "ext": ext,
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "path": str(path),
        "user_id": user_id,
        "created_at": time.time(),
        "expires_at": time.time() + config.SCREENSHOT_TTL_MINUTES * 60,
        "status": PENDING,
    }
    _REGISTRY[token] = record
    _trim()
    return {
        "image_id": token,
        "filename": record["filename"],
        "mime": mime,
        "size_bytes": record["size_bytes"],
        "sha256": record["sha256"],
        "expires_in_seconds": config.SCREENSHOT_TTL_MINUTES * 60,
    }


def get_record(image_id: str, user_id: int | None = None) -> dict[str, Any]:
    _sweep()
    record = _REGISTRY.get(str(image_id))
    if not record or int(record["user_id"] or 0) != int(user_id or 0):
        raise ImageImportError("这张截图已经过期或不存在了，请重新上传。")
    return record


def read_bytes(record: dict[str, Any]) -> bytes:
    try:
        return Path(record["path"]).read_bytes()
    except OSError as exc:
        raise ImageImportError("这张截图的临时文件已经不见了，请重新上传。") from exc


def _move_bucket(record: dict[str, Any], bucket: str) -> None:
    """把原图在 pending / processed / failed 之间挪一下。"""
    if bucket not in (PENDING, PROCESSED, FAILED):
        return
    try:
        target_dir = _user_dir(record["user_id"], bucket)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / Path(record["path"]).name
        Path(record["path"]).replace(target)
        record["path"] = str(target)
        record["status"] = bucket
    except OSError:
        pass


def _finish(record: dict[str, Any], outcome: str) -> None:
    """识别成功后的收尾：删除（或按配置保留）原图。

    失败**不在这里处理**：失败时原图要留在 failed 目录、身份也留在 registry 里，
    这样 TTL 之内用户可以直接重试，不必重新上传（见 recognize_all 的失败分支）。
    """
    if outcome != "ok" and outcome != "empty":
        return
    if config.SCREENSHOT_KEEP_PROCESSED:
        _move_bucket(record, PROCESSED)
        _REGISTRY.pop(record["image_id"], None)
        return
    _unlink_quietly(record["path"])
    _REGISTRY.pop(record["image_id"], None)


def discard(image_ids: list[str], user_id: int | None = None) -> int:
    """取消这次上传的截图。

    **先查归属、再动数据**：以前的写法先 `pop` 再比 owner，
    等于别人用你的 image_id 请求一次就能把你内存里的记录删掉（文件还在，但你再也读不到了）。
    """
    removed = 0
    for image_id in image_ids or []:
        record = _REGISTRY.get(str(image_id))
        if record is None:
            continue
        if int(record["user_id"] or 0) != int(user_id or 0):
            continue
        _REGISTRY.pop(str(image_id), None)
        _unlink_quietly(record["path"])
        removed += 1
    return removed


def settle_stale_running(minutes: int | None = None) -> int:
    """处理"上次进程没结算"的视觉调用：`running` 标 interrupted，过期的 `reserved` 退回 cancelled。

    为什么要标：网络请求期间进程被杀，日志会永远停在 `running`。
    - **`running` 不影响额度**：额度按当天条数算，`running` 与 `interrupted` 一样算"用掉了"，
      所以标它不会让用户凭空多出额度，只是让日志不再说谎；
    - **`reserved` 要退回**：预占之后、还没来得及发请求就中断的，一次都没发出去，
      按"没发生调用"处理（`cancelled`，不计次），否则用户会被自己的预占卡死；
    - 并发占用另有 5 分钟窗口（`ai_service.RUNNING_STALE_MINUTES`），过期的不再占坑。
    """
    if minutes is None:
        minutes = ai_service.RUNNING_STALE_MINUTES
    # 时间比较交给 SQLite，不在 Python 里拼字符串：
    # `db.now_iso()` 存的是本地时间的 ISO 格式（`2026-10-28T19:00:00.123456`，带 T 和微秒），
    # 而 `datetime('now','localtime')` 是空格分隔且没有微秒。直接按文本比会错位
    # （'2026-10-28T19:00:00.123456' > '2026-10-28 19:00:00' 恒成立，等于永远清不掉）。
    # 所以先归一化：取前 19 个字符、把 T 换回空格，再交给 julianday 比大小。
    # 该写法同时兼容历史上空格分隔的老记录，也沿用本地时间口径（与 `db.today_str()` 一致）。
    cutoff = f"-{int(minutes)} minutes"
    stale = (
        " SELECT id FROM ai_call_log"
        " WHERE kind = 'vision' AND status = ?"
        " AND julianday(replace(substr(called_at, 1, 19), 'T', ' '))"
        "     <= julianday('now', 'localtime', ?)"
    )
    with db.immediate_connect() as conn:
        released = conn.execute(
            "UPDATE ai_call_log SET status = 'cancelled', ok = 0, error_kind = 'cancelled'"
            " WHERE id IN (" + stale + ")",
            ("reserved", cutoff),
        )
        settled = conn.execute(
            "UPDATE ai_call_log SET status = 'interrupted', ok = 0, error_kind = 'interrupted'"
            " WHERE id IN (" + stale + ")",
            ("running", cutoff),
        )
        return int(released.rowcount or 0) + int(settled.rowcount or 0)


def cleanup_expired() -> int:
    """按文件修改时间清理过期截图（含"进程重启后没人管"的残留）。"""
    _sweep()
    # 顺手把上次进程遗留的 running 调用标成 interrupted（不影响额度，只让状态说真话）
    try:
        settle_stale_running()
    except sqlite3.Error:
        pass
    removed = 0
    root = config.screenshot_root()
    if not root.exists():
        return 0
    deadline = time.time() - config.SCREENSHOT_TTL_MINUTES * 60
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < deadline:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def delete_user_files(user_id: int | None) -> int:
    """删号时清理这个用户的截图目录、内存索引和识别预览暂存。"""
    for image_id, record in list(_REGISTRY.items()):
        if int(record["user_id"] or 0) == int(user_id or 0):
            _REGISTRY.pop(image_id, None)
    for token, item in list(_PREVIEWS.items()):
        if int(item.get("user_id") or 0) == int(user_id or 0):
            _PREVIEWS.pop(token, None)
    folder = config.screenshot_root() / f"u{int(user_id or 0)}"
    if not folder.exists():
        return 0
    count = sum(1 for _ in folder.rglob("*") if _.is_file())
    try:
        shutil.rmtree(folder)
    except OSError:
        return 0
    return count


def stats() -> dict[str, Any]:
    _sweep()
    return {
        "pending_images": len(_REGISTRY),
        "max_per_batch": config.MAX_SCREENSHOTS_PER_BATCH,
        "max_bytes": config.MAX_IMAGE_BYTES,
        "ttl_minutes": config.SCREENSHOT_TTL_MINUTES,
        "keep_processed": config.SCREENSHOT_KEEP_PROCESSED,
        "model": image_ocr.status(),
    }


# ------------------------------------------------------------------ 额度（按用户+按服务）


def quota_state(conn: sqlite3.Connection, user_id: int | None) -> dict[str, Any]:
    today = db.today_str()
    limit = max(1, int(config.VISION_DAILY_LIMIT))
    service_limit = max(1, int(config.VISION_SERVICE_DAILY_LIMIT))
    mine = db.fetch_one(
        conn,
        "SELECT COUNT(*) AS n FROM ai_call_log WHERE user_id IS ? AND kind = 'vision'"
        " AND call_date = ? AND cache_hit = 0 AND status <> 'cancelled'",
        (user_id, today),
    )["n"]
    everyone = db.fetch_one(
        conn,
        "SELECT COUNT(*) AS n FROM ai_call_log WHERE kind = 'vision' AND call_date = ?"
        " AND cache_hit = 0 AND status <> 'cancelled'",
        (today,),
    )["n"]
    return {
        "limit": limit,
        "used": int(mine),
        "left": max(0, limit - int(mine)),
        "service_used": int(everyone),
        "service_limit": service_limit,
        "service_left": max(0, service_limit - int(everyone)),
        "date": today,
    }


COUNT_SQL = (
    "SELECT COUNT(*) AS n FROM ai_call_log WHERE kind = 'vision'"
    " AND call_date = ? AND cache_hit = 0 AND status <> 'cancelled'"
)


def _reserve_batch(
    user_id: int | None, image_ids: list[str], request_key: str
) -> list[dict[str, Any]]:
    """在**任何网络请求之前**，把这一批真正需要的新调用名额一次性原子预占。

    为什么要整批预占（对应复核意见一）：
    - 逐张预占会出现「第一张已经花掉额度并删了原图，第二张才发现额度不够」，
      整批报错、第一张的结果也跟着丢——付了钱没拿到东西；
    - 所以先算清楚这一批需要几次新调用，一次 `BEGIN IMMEDIATE` 里检查并全部插入；
      不够就整批拒绝，provider 一次都不调，图片和身份保持原样（还能继续用/换批次）；
    - 预占行状态是 `reserved`，真正要发请求时才改成 `running`。两者都算"占住额度"
      （否则并发批次会超卖），但没发出去的预占会退回 `cancelled` 并且**不计次**，
      与"已经付过钱的失败调用"（`failed`/`timeout` 等，照常计次）严格区分。
    - 同一个 `request_key + image_id` 已经存在记录时视为重复请求，不再预占也不再计费。
    """
    today = db.today_str()
    now = db.now_iso()
    limit = max(1, int(config.VISION_DAILY_LIMIT))
    service_limit = max(1, int(config.VISION_SERVICE_DAILY_LIMIT))

    plan: list[dict[str, Any]] = []
    with db.immediate_connect() as conn:
        for image_id in image_ids:
            money_key = f"{request_key}:{image_id}"
            existing = conn.execute(
                "SELECT id FROM ai_call_log WHERE request_key = ? AND kind = 'vision' LIMIT 1",
                (money_key,),
            ).fetchone()
            plan.append(
                {
                    "image_id": image_id,
                    "request_key": money_key,
                    "log_id": int(existing["id"]) if existing else None,
                    "repeated": bool(existing),
                }
            )

        need = sum(1 for item in plan if not item["repeated"])
        if not need:
            return plan

        mine = conn.execute(
            COUNT_SQL + " AND user_id IS ?", (today, user_id)
        ).fetchone()["n"]
        if int(mine) + need > limit:
            left = max(0, limit - int(mine))
            raise ai_service.AIError(
                "quota_exceeded",
                f"今天的图片识别次数不够这一批：还能识别 {left} 张，这次选了 {need} 张。"
                " 可以先少选几张，明天再继续。",
                status=429,
                extra={"quota": {"used": int(mine), "limit": limit, "needed": need}},
            )
        everyone = conn.execute(COUNT_SQL, (today,)).fetchone()["n"]
        if int(everyone) + need > service_limit:
            raise ai_service.AIError(
                "service_quota_exceeded",
                f"今天整个服务的图片识别额度不够这一批（上限 {service_limit} 次），明天再试。",
                status=429,
                extra={
                    "quota": {
                        "service_used": int(everyone),
                        "service_limit": service_limit,
                        "needed": need,
                    }
                },
            )

        for item in plan:
            if item["repeated"]:
                continue
            cursor = conn.execute(
                "INSERT INTO ai_call_log"
                " (user_id, called_at, call_date, kind, purpose, ok, status, request_key, cache_hit)"
                " VALUES (?,?,?,'vision','image_ocr',0,'reserved',?,0)",
                (user_id, now, today, item["request_key"]),
            )
            item["log_id"] = int(cursor.lastrowid)
    return plan


def _start_call(log_id: int) -> None:
    """把预占改成"真的要发请求了"。从这一刻起这次调用就会计次（失败也算）。"""
    with db.immediate_connect() as conn:
        cursor = conn.execute(
            "UPDATE ai_call_log SET status = 'running' WHERE id = ? AND status = 'reserved'",
            (log_id,),
        )
        if not cursor.rowcount:
            raise ai_service.AIError(
                "quota_released",
                "这次调用的名额已经不能用了，请重新识别。",
                status=409,
            )


def _release_reservations(log_ids: list[int]) -> int:
    """把没有真正发出去的名额退回：标 `cancelled`（不计次），不是删除记录。"""
    ids = [int(item) for item in log_ids if item]
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with db.immediate_connect() as conn:
        cursor = conn.execute(
            f"UPDATE ai_call_log SET status = 'cancelled', ok = 0, error_kind = 'cancelled'"
            f" WHERE status = 'reserved' AND id IN ({placeholders})",
            ids,
        )
        return int(cursor.rowcount or 0)


def _begin_call(user_id: int | None, *, image_id: str, request_key: str) -> tuple[int, bool]:
    """单张预占（保留给并发/单元测试用的旧入口），内部走 `_reserve_batch`。

    真正的编排请用 `_reserve_batch` + `_start_call`：整批预占才不会出现"第一张成功、
    第二张额度不足导致整批失败"的半途丢失。
    """
    plan = _reserve_batch(user_id, [image_id], request_key)
    item = plan[0]
    if not item["repeated"]:
        _start_call(item["log_id"])
    return int(item["log_id"]), bool(item["repeated"])


def _finish_call(log_id: int, *, ok: bool, status: str, latency_ms: int) -> None:
    """结算一条调用记录。**单独短事务**，失败也要落盘（失败同样计次）。"""
    try:
        with db.immediate_connect() as conn:
            conn.execute(
                "UPDATE ai_call_log SET ok = ?, status = ?, latency_ms = ?, error_kind = ?"
                " WHERE id = ?",
                (1 if ok else 0, status, latency_ms, "" if ok else status, log_id),
            )
    except sqlite3.Error:
        # 结算失败不能让"这次识别已经成功"变成异常；额度记录最多少一条，
        # 但用户已经付过的那次调用仍然算数（配额按条数算，少记只会更宽松）。
        pass


# ------------------------------------------------------------------ 识别编排


def recognize_all(
    conn: sqlite3.Connection,
    image_ids: list[str],
    *,
    platform_hint: str = "",
    user_id: int | None = None,
    request_key: str = "",
) -> dict[str, Any]:
    """逐张识别并合并成一个批次。

    顺序很重要（对应复核意见三、五）：
    1. 先校验**图片归属**——别人的 image_id 当作不存在，直接拒绝（不碰模型）；
    2. 再做**图片发送同意**检查——没同意时一张都不会发给服务商；
    3. 然后一张图一次调用、一次计费、一条日志；
    4. 任何一张失败都不写账本；成功的那些行仍然可以拿去检查（部分成功要如实显示）。
    """
    if not image_ids:
        raise ImageImportError("先选至少一张截图。")
    if len(image_ids) > config.MAX_SCREENSHOTS_PER_BATCH:
        raise ImageImportError(
            f"一次最多 {config.MAX_SCREENSHOTS_PER_BATCH} 张截图，现在有 {len(image_ids)} 张，"
            "请分批导入。"
        )

    records = [get_record(image_id, user_id) for image_id in image_ids]
    # 归属通过之后才谈"要不要发出去"：没同意就到这里为止，provider 一次都不调。
    ai_service.ensure_screenshot_consent(conn, user_id)
    key = request_key or f"shot-{secrets.token_hex(8)}"

    rows: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    warnings: list[str] = []
    platform_votes: dict[str, int] = {}
    platform_sources: set[str] = set()
    failures = 0
    repeats = 0
    next_row = 1

    # 整批预占：额度不够在这里就整批拒绝，provider 一次都不调，图片还能继续用。
    plan = _reserve_batch(user_id, [record["image_id"] for record in records], key)
    started_ids: set[int] = set()
    pending_ids = [int(item["log_id"]) for item in plan if not item["repeated"]]

    def _release_pending() -> None:
        """退回还没真正发出去的预占（`reserved` → `cancelled`，不计次）。

        注意粒度：**只退真正没用上的**。单张出错时调用方必须用
        `_release_reservations([log_id])` 只退它自己，不能退后面还在排队的图片，
        否则后续 `_start_call()` 会撞上 `quota_released`，把整批（连同已经
        成功的结果）一起拖垮。
        """
        _release_reservations([item for item in pending_ids if item not in started_ids])

    try:
        for record, slot in zip(records, plan):
            started = time.time()
            log_id = int(slot["log_id"])
            if slot["repeated"]:
                repeats += 1
                files.append(
                    {
                        "image_id": record["image_id"],
                        "filename": record["filename"],
                        "status": "repeated",
                        "status_label": "这次请求已经处理过",
                        "error": "同一次请求不会重复调用模型；要重新识别请点「重新识别」（会算一次新的）。",
                        "error_kind": "repeated_request",
                        "rows": 0,
                    }
                )
                warnings.append(f"「{record['filename']}」这次没有重复调用模型。")
                continue

            try:
                data = read_bytes(record)
            except ImageImportError as exc:
                # 连文件都没读到，就谈不上"发出去"：只退它自己这一张的名额，
                # 后面还没处理的图片照常继续（对应复核意见一）。
                _release_reservations([log_id])
                failures += 1
                files.append(
                    {
                        "image_id": record["image_id"],
                        "filename": record["filename"],
                        "status": "failed",
                        "status_label": STATUS_LABELS["failed"],
                        "error": str(exc),
                        "error_kind": "bad_image",
                        "rows": 0,
                        "retryable": False,
                    }
                )
                warnings.append(str(exc))
                continue

            try:
                _start_call(log_id)
            except ai_service.AIError as exc:
                # 名额在排队期间失效（被并发批次抢走、被清理标成 cancelled 等）：
                # 只让这一张失败并说清原因，已经成功的结果必须保住。
                _release_reservations([log_id])
                failures += 1
                files.append(
                    {
                        "image_id": record["image_id"],
                        "filename": record["filename"],
                        "status": "failed",
                        "status_label": STATUS_LABELS["failed"],
                        "error": str(exc),
                        "error_kind": exc.code or "quota_released",
                        "rows": 0,
                        "retryable": True,
                    }
                )
                warnings.append(f"「{record['filename']}」这次没能开始识别：{exc}")
                continue
            started_ids.add(log_id)

            try:
                result = image_ocr.recognize(
                    data,
                    record["filename"],
                    platform_hint=platform_hint,
                    image_id=record["image_id"],
                    start_row_no=next_row,
                )
            except image_ocr.VisionFailed as exc:
                failures += 1
                _finish_call(
                    log_id,
                    ok=False,
                    status=exc.kind or "failed",
                    latency_ms=int((time.time() - started) * 1000),
                )
                # 失败图片保留在 TTL 内（挪到 failed 目录、身份还在），
                # 这样用户可以直接重试，不必重新上传。
                _move_bucket(record, FAILED)
                files.append(
                    {
                        "image_id": record["image_id"],
                        "filename": record["filename"],
                        "status": "failed",
                        "status_label": STATUS_LABELS["failed"],
                        "error": str(exc),
                        "error_kind": exc.kind,
                        "rows": 0,
                        "retryable": True,
                    }
                )
                warnings.append(f"「{record['filename']}」没识别成功：{exc}")
                continue
            except ImageImportError as exc:
                failures += 1
                _finish_call(
                    log_id,
                    ok=False,
                    status="bad_image",
                    latency_ms=int((time.time() - started) * 1000),
                )
                files.append(
                    {
                        "image_id": record["image_id"],
                        "filename": record["filename"],
                        "status": "failed",
                        "status_label": STATUS_LABELS["failed"],
                        "error": str(exc),
                        "error_kind": "bad_image",
                        "rows": 0,
                        "retryable": False,
                    }
                )
                warnings.append(str(exc))
                continue

            _finish_call(
                log_id, ok=True, status="ok", latency_ms=int((time.time() - started) * 1000)
            )

            if platform_hint:
                platform_votes[result["platform"]] = platform_votes.get(result["platform"], 0) + 1
                platform_sources.add("user")
            else:
                platform_votes[result["platform"]] = platform_votes.get(result["platform"], 0) + 1
                platform_sources.add(result["platform_source"])

            if not result["rows"]:
                _finish(record, "empty")
                files.append(
                    {
                        "image_id": record["image_id"],
                        "filename": record["filename"],
                        "status": "empty",
                        "status_label": STATUS_LABELS["empty"],
                        "error": "",
                        "error_kind": "",
                        "rows": 0,
                        "retryable": True,
                    }
                )
                warnings.append(f"「{record['filename']}」里没有读到任何交易。")
                continue

            rows.extend(result["rows"])
            next_row += len(result["rows"])
            warnings.extend(result["warnings"])
            _finish(record, "ok")
            files.append(
                {
                    "image_id": record["image_id"],
                    "filename": record["filename"],
                    "status": "ok",
                    "status_label": STATUS_LABELS["ok"],
                    "error": "",
                    "error_kind": "",
                    "rows": len(result["rows"]),
                    "retryable": False,
                }
            )
    finally:
        # 不管中途是正常结束还是被意外异常打断，都别把没发出的名额留在 `reserved`。
        _release_pending()

    # 走到这里还没发出去的名额（重复请求、读到空图等）一律退回，不计次。
    _release_pending()

    platform, platform_source, platform_note = _decide_platform(platform_votes, platform_hint)

    if not rows:
        # 一张截图都没读出交易，也算"这次没结果"：不能返回空预览让用户
        # 以为"识别成功、只是没有账单"。留在页面上，让他换图或重试。
        first = next((item for item in files if item["status"] in ("failed", "empty")), None)
        if repeats and not first:
            raise ImageImportError(
                "这次请求已经处理过了，没有重复调用模型。要重新识别请点「重新识别」。"
            )
        kind = (first or {}).get("error_kind") or "empty"
        message = (first or {}).get("error") or (
            "这几张截图里都没有读到任何交易。可以换一张更清楚的图，或者先用 Excel 导入。"
        )
        raise image_ocr.VisionFailed(message, kind or "empty")

    if failures and failures == len(records):
        first = next((item for item in files if item["status"] == "failed"), None)
        kind = (first or {}).get("error_kind") or ""
        message = (first or {}).get("error") or "这几张截图都没识别成功。"
        if kind in ("bad_json", "empty", "timeout", "network", "auth", "rate_limit", "bad_request", "server"):
            raise image_ocr.VisionFailed(message, kind)
        raise ImageImportError(
            "这几张截图都没识别成功"
            + ("：" + warnings[0] if warnings else "。")
            + " 可以换一张更清楚的图再试。"
        )

    # 分类记忆：识别出商户/商品之后才可能命中，命中只省"文字分类"那一步，
    # 视觉调用已经发生、也照常计次。命中信息逐行挂在 memory 上供前端显示来源。
    memory_info = {"applied": 0, "exact": 0, "merchant": 0, "note": ""}
    try:
        memory_info = category_memory.apply_to_rows(conn, user_id=user_id, rows=rows)
    except Exception:  # 记忆只是加分项，坏掉不该让整批识别失败
        memory_info = {
            "applied": 0,
            "exact": 0,
            "merchant": 0,
            "note": "这次没能套用分类记忆，不影响导入。",
        }

    return {
        "platform": platform,
        "platform_source": platform_source,
        "platform_note": platform_note,
        "rows": rows,
        "files": files,
        "warnings": warnings,
        "image_count": len(records),
        "failed_count": failures,
        "repeated_count": repeats,
        "memory": memory_info,
        "quota": quota_state(conn, user_id),
    }


def _decide_platform(votes: dict[str, int], hint: str) -> tuple[str, str, str]:
    if hint in ("alipay", "wechat"):
        return hint, "user", "平台来自用户选择"
    real = {key: value for key, value in votes.items() if key in ("alipay", "wechat")}
    if len(real) > 1:
        # 一批里同时出现支付宝和微信：不要偷偷投票选一个，否则"平台+交易号"
        # 去重会串平台。直接让用户分开导（两次最终仍进同一本账）。
        raise ImageImportError(
            "这批截图里同时出现了支付宝和微信的账单。请按平台分开导入两次："
            "分开导入的记录一样会进同一本账，去重和预算都会照常合并。"
        )
    if real:
        best = max(real, key=lambda key: real[key])
        return best, "model", "平台来自模型识别（请确认）"
    return "unknown", "unknown", "平台无法确认，请选择"


# ------------------------------------------------------------------ 拼成"预览"结构


def build_preview_from_rows(
    rows: list[dict[str, Any]],
    *,
    platform: str,
    files: list[dict[str, Any]] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """把识别结果整理成 `import_excel.build_preview()` 同形状的字典。

    这样 `import_commit.build_check_from_preview()` 一行都不用改，
    去重、冲突、余额归属、预算影响、幂等提交全都自动复用。
    """
    files = files or []
    counts = {
        "parsed": 0,
        "importable": 0,
        "needs_fix": 0,
        "skipped": 0,
        "defaulted": {"direction": 0, "status": 0, "category": 0},
    }
    for row in rows:
        if row["action"] == "skip":
            counts["skipped"] += 1
            continue
        counts["parsed"] += 1
        if row["action"] == "needs_fix":
            counts["needs_fix"] += 1
        else:
            counts["importable"] += 1

    filenames = [item["filename"] for item in files if item.get("filename")]
    return {
        "source": "image",
        "sheet": "截图" + (f"（{len(filenames)} 张）" if filenames else ""),
        "header_row": 0,
        "headers": [],
        "mapping": {},
        "defaults": {},
        "platform": {
            "platform": platform,
            "label": {"alipay": "支付宝", "wechat": "微信"}.get(platform, "不确定"),
            "evidence": "",
            "score": 0,
        },
        "rows": rows,
        "counts": counts,
        "missing_required": [],
        "limits": {"max_rows": len(rows), "max_columns": 0, "max_bytes": config.MAX_IMAGE_BYTES},
        "files": files,
        "warnings": warnings or [],
        "file": {
            "file_id": "images:" + (files[0]["image_id"] if files else "none"),
            "filename": "、".join(filenames)[:120] or "截图",
            "size_bytes": 0,
            "sha256": hashlib.sha256(
                "|".join(item.get("sha256", "") for item in files).encode("utf-8")
            ).hexdigest(),
        },
    }


def preview_json(preview: dict[str, Any]) -> str:
    return json.dumps(preview, ensure_ascii=False)


# ------------------------------------------------------------------ 识别结果的暂存

# 识别结果只在服务端暂存：前端拿到 token，改值只发改动，不把整份行数据来回搬。
# 这样"模型返回什么"和"用户改了什么"是两件事，检查阶段仍然由服务端决定最终值。
_PREVIEWS: dict[str, dict[str, Any]] = {}


def save_preview(preview: dict[str, Any], user_id: int | None) -> str:
    _sweep_previews()
    token = secrets.token_hex(10)
    _PREVIEWS[token] = {
        "preview": preview,
        "user_id": user_id,
        "created_at": time.time(),
        "expires_at": time.time() + config.SCREENSHOT_TTL_MINUTES * 60,
    }
    return token


def load_preview(token: str, user_id: int | None) -> dict[str, Any]:
    _sweep_previews()
    record = _PREVIEWS.get(str(token))
    if not record or int(record["user_id"] or 0) != int(user_id or 0):
        raise ImageImportError("这次识别的结果已经过期了，请回到截图导入页重新识别一次。")
    return record["preview"]


def drop_preview(token: str) -> None:
    _PREVIEWS.pop(str(token), None)


def _sweep_previews() -> None:
    now = time.time()
    for token, record in list(_PREVIEWS.items()):
        if record["expires_at"] <= now:
            _PREVIEWS.pop(token, None)


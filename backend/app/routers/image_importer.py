"""消费截图导入接口（阶段 4）。

数据流故意和 Excel 导入一模一样，只是第一步换了：

1. POST /api/import/images            上传 1–5 张截图 → 只存到临时目录，返回 image_id
2. POST /api/import/images/recognize  视觉模型逐张识别 → 合并成"预览行"
3. POST /api/import/images/check      复用 import_commit 的去重/冲突/余额归属/预算影响
4. POST /api/import/commit            复用同一个确认导入（原子、幂等）

三条铁律：
- **不写账单**：前三个接口都不碰 transactions；
- **不返回路径**：前端只拿到 image_id 和文件名，永远拿不到磁盘路径；
- **不伪造成功**：模型没配、超时、返回非法 JSON 都如实报错，并允许重试。
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, UploadFile

from .. import config, db
from ..schemas import (
    ImageCheckIn,
    ImageConsentIn,
    ImageDiscardIn,
    ImageRecognizeIn,
)
from ..services import ai_service, image_import, image_ocr, import_commit
from ..services.scope import Scope, get_scope

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/import/images", tags=["image-import"])


def _limits() -> dict:
    return {
        "max_files": config.MAX_SCREENSHOTS_PER_BATCH,
        "max_bytes": config.MAX_IMAGE_BYTES,
        "daily_limit": config.VISION_DAILY_LIMIT,
        "ttl_minutes": config.SCREENSHOT_TTL_MINUTES,
        "accepted": ["png", "jpeg"],
    }


@router.get("/status")
def image_status(scope: Scope = Depends(get_scope)):
    """图片识别能力、同意状态与今天还剩几次额度（不含任何路径、密钥）。"""
    with db.connect() as conn:
        quota = image_import.quota_state(conn, scope.user_id)
        pref = ai_service.personas.get_pref(conn, scope.user_id)
        consent_ok = ai_service.screenshot_consent_ok(pref)
    status = image_ocr.status()
    return {
        "ok": True,
        "configured": bool(status.get("configured")),
        "status_text": status.get("status_text") or "未配置图片识别服务",
        "model": status.get("model") or "",
        "quota": quota,
        "limits": _limits(),
        "consent": {
            "agreed": bool(consent_ok),
            "version": config.AI_SCREENSHOT_CONSENT_VERSION,
            "agreed_at": pref.get("screenshot_consent_at") or "",
            "agreed_version": pref.get("screenshot_consent_version") or "",
        },
        "note": (
            "截图只存在这台电脑的临时目录里，识别完默认删掉原图；"
            "发出去的是图片本身，不会把你的 Excel 或账本明细发给模型。"
        ),
    }


@router.post("/consent")
def set_consent(payload: ImageConsentIn, scope: Scope = Depends(get_scope)):
    """记录（或撤回）"允许把原始截图发给视觉模型服务商"这一次独立同意。"""
    with db.connect() as conn:
        pref = ai_service.personas.set_pref(
            conn,
            scope.user_id,
            screenshot_consent=bool(payload.agree),
            screenshot_consent_version=config.AI_SCREENSHOT_CONSENT_VERSION,
        )
    agreed = ai_service.screenshot_consent_ok(pref)
    return {
        "ok": True,
        "consent": {
            "agreed": agreed,
            "version": config.AI_SCREENSHOT_CONSENT_VERSION,
            "agreed_at": pref.get("screenshot_consent_at") or "",
            "agreed_version": pref.get("screenshot_consent_version") or "",
        },
        "message": (
            "已同意：识别时会把原图发给配置的视觉模型服务商。"
            if agreed
            else "已撤回：以后不会再调用图片识别模型；已经导入的账单不受影响。"
        ),
    }


@router.post("")
async def upload_images(
    files: list[UploadFile], scope: Scope = Depends(get_scope)
):
    """一次上传 1–5 张 PNG/JPEG 截图。"""
    if not files:
        raise HTTPException(status_code=400, detail="先选至少一张截图再上传。")
    if len(files) > config.MAX_SCREENSHOTS_PER_BATCH:
        raise HTTPException(
            status_code=400,
            detail=(
                f"一次最多 {config.MAX_SCREENSHOTS_PER_BATCH} 张截图，"
                f"这次选了 {len(files)} 张，请分批导入。"
            ),
        )

    image_import.cleanup_expired()
    saved: list[dict] = []
    try:
        for item in files:
            filename = (item.filename or "截图").strip() or "截图"
            limit = config.MAX_IMAGE_BYTES
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = await item.read(512 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"「{filename}」超过 {limit // (1024 * 1024)} MB 的上限，"
                            "请先压缩或截小一点再上传。"
                        ),
                    )
                chunks.append(chunk)
            data = b"".join(chunks)
            try:
                saved.append(image_import.save_upload(data, filename, scope.user_id))
            except (image_import.ImageImportError, image_ocr.VisionFailed, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        # 中途失败（第 3 张太大、第 4 张不是图片…）时，把本次已经存下的
        # 那几张一起删掉：否则它们会留在临时目录里，用户手里却没有 image_id。
        if saved:
            image_import.discard([item["image_id"] for item in saved], scope.user_id)
        raise

    return {
        "ok": True,
        "images": saved,
        "limits": _limits(),
        "message": f"收到 {len(saved)} 张截图，点「开始识别」让模型读一遍。",
    }


@router.post("/recognize")
def recognize(payload: ImageRecognizeIn, scope: Scope = Depends(get_scope)):
    """逐张识别并合并成一个批次。失败不写库，保留原图以便重试。"""
    try:
        with db.connect() as conn:
            result = image_import.recognize_all(
                conn,
                list(payload.image_ids),
                platform_hint=payload.platform,
                user_id=scope.user_id,
                request_key=payload.request_key,
            )
    except ai_service.AIError as exc:
        # 未配置 → 503；没同意/同意过期 → 403。**这两种情况一张图都没发出去。**
        # detail 保持字符串（前端直接显示），错误码放在头里给程序判断。
        raise HTTPException(
            status_code=exc.status,
            detail=exc.message,
            headers={"X-Error-Code": exc.code},
        ) from exc
    except image_ocr.VisionNotConfigured as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
            headers={"X-Error-Code": "vision_not_configured"},
        ) from exc
    except image_ocr.VisionFailed as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
            headers={"X-Error-Code": exc.kind or "vision_failed"},
        ) from exc
    except (image_import.ImageImportError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
            headers={"X-Error-Code": "image_import_error"},
        ) from exc

    platform_key = str(result.get("platform") or "unknown")
    platform_info = {
        "platform": platform_key,
        "label": {"alipay": "支付宝", "wechat": "微信"}.get(platform_key, "不确定"),
        "source": result.get("platform_source") or "unknown",
        "note": result.get("platform_note") or "平台无法确认，请选择",
    }
    preview = image_import.build_preview_from_rows(
        result.get("rows") or [],
        platform=platform_key,
        files=result.get("files") or [],
        warnings=result.get("warnings") or [],
    )
    preview_id = image_import.save_preview(preview, scope.user_id)
    return {
        "ok": True,
        "preview_id": preview_id,
        "preview": preview,
        "platform": platform_info,
        "files": result.get("files") or [],
        "warnings": result.get("warnings") or [],
        "usage": result.get("quota") or {},
        "writes_ledger": False,
        "message": "识别完成，下面是候选行；改完再点「检查这批账单」。",
    }


@router.post("/check")
def check(payload: ImageCheckIn, scope: Scope = Depends(get_scope)):
    """把识别结果送进现有检查流程（去重、冲突、余额归属、预算影响）。"""
    try:
        preview = image_import.load_preview(payload.preview_id, scope.user_id)
    except image_import.ImageImportError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc

    preview = dict(preview)
    preview["platform"] = dict(preview.get("platform") or {})
    preview["platform"]["platform"] = payload.platform

    params = {
        "source": "image",
        "sheet": preview.get("sheet") or "截图",
        "header_row": 0,
        "platform": payload.platform,
        "mapping": {},
        "defaults": {},
        "edits": [item.model_dump() for item in payload.edits],
        "excluded_rows": payload.excluded_rows,
        "include_rows": payload.include_rows,
        "ownership": [item.model_dump() for item in payload.ownership],
        "preview": image_import.preview_json(preview),
    }

    try:
        with db.connect() as conn:
            summary = import_commit.build_check_from_preview(
                conn, preview, params, user_id=scope.user_id
            )
            file_info = preview.get("file") or {}
            stored = SimpleNamespace(
                file_id=str(file_info.get("file_id") or payload.preview_id),
                filename=str(file_info.get("filename") or "截图"),
                sha256=str(file_info.get("sha256") or payload.preview_id),
                size_bytes=int(file_info.get("size_bytes") or 0),
            )
            saved = import_commit.save_check(conn, stored, params, summary, scope.user_id)
    except import_commit.ImportCheckError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "ok": True,
        "check_id": saved["check_id"],
        "status": saved["status"],
        "reused": bool(saved.get("reused")),
        "summary": summary,
        "writes_ledger": False,
        "message": "以上只是检查结果，还没有写进账单。",
    }


@router.delete("")
def discard(payload: ImageDiscardIn | None = None, scope: Scope = Depends(get_scope)):
    """丢弃这些截图（不写账单，顺手删掉临时文件）。"""
    ids = list(payload.image_ids) if payload else []
    removed = image_import.discard(ids, scope.user_id)
    return {
        "ok": True,
        "removed": removed,
        "message": "这些截图已经丢掉了。" if removed else "没有找到可丢弃的截图。",
    }

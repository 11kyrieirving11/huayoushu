"""Excel 导入接口（阶段 2A）。

数据流（这一阶段只走到第 3 步，第 4 步在 2B）：

1. POST /api/import/upload  上传文件 → 只看结构：工作表、猜表头、样例行、列名
2. POST /api/import/preview 选工作表/表头/映射 → 标准化成预览行（含问题原因）
3. 前端在预览表里改字段、勾选要导入的行
4. （2B）POST /api/import/confirm → 事务写库 + 去重 + 余额归属

这一阶段的重要约定：
- **不写 transactions 表**，不碰预算；
- 上传的文件只放内存（import_store），30 分钟没人用自动清掉，不落磁盘；
- 解析是纯函数，测试可以直接喂 bytes。
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse

from .. import config, db
from ..schemas import ImportColumnsIn, ImportPreviewIn
from ..services import category_memory, import_excel, import_store
from ..services import platform as platform_detect
from ..services.scope import Scope, get_scope

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/import", tags=["import"])

SAMPLES_DIR = config.PROJECT_ROOT / "samples"


def _file_meta(stored) -> dict:
    return {
        "file_id": stored.file_id,
        "filename": stored.filename,
        "size_bytes": stored.size_bytes,
        "sha256": stored.sha256,
    }


@router.post("/upload")
async def upload(file: UploadFile, scope: Scope = Depends(get_scope)):
    """接收 .xlsx，返回它的结构信息（工作表、表头猜测、列名与样例）。"""
    filename = (file.filename or "").strip()
    limit = config.MAX_XLSX_BYTES
    # 边读边数，超限立刻停，避免把超大文件整个读进内存
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"文件超过 {limit / 1024 / 1024:.0f} MB 的上限。"
                    "可以先在 Excel 里只保留需要的几个月再上传。"
                ),
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    await file.close()

    try:
        info = import_excel.inspect_workbook(data, filename)
    except import_excel.ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    for sheet in info["sheets"]:
        sheet["mapping_suggestions"] = import_excel.suggest_mapping(sheet["columns"])

    # 顺手把平台认出来（支付宝/微信的表头列名差别很大），让前端一开始就能
    # 预选「账单来自哪个平台」，用户还能改。
    headers = []
    if info["sheets"]:
        first = info["sheets"][0]
        headers = [column["name"] for column in first["columns"]]
    detected = platform_detect.detect_platform(headers, info["filename"])

    stored = import_store.put(
        data,
        info["filename"],
        info["sha256"],
        meta={"sheet_count": len(info["sheets"])},
        owner_id=scope.user_id,
    )
    logger.info(
        "导入上传：%s（%s 字节，%s 个工作表，平台=%s）→ %s",
        info["filename"],
        info["size_bytes"],
        len(info["sheets"]),
        detected["platform"],
        stored.file_id,
    )
    return {
        "ok": True,
        "file": _file_meta(stored),
        "sheets": info["sheets"],
        "platform": detected,
        "limits": info["limits"],
        "message": (
            "文件读出来了，下一步选工作表、表头和每列对应的字段。"
            "这一步不会改动你的账单。"
        ),
    }


@router.post("/columns")
def columns(payload: ImportColumnsIn, scope: Scope = Depends(get_scope)):
    """按指定的表头行重新取列名与样例；不写库、不改暂存内容。"""
    stored = import_store.get(payload.file_id, scope.user_id)
    if stored is None:
        raise HTTPException(
            status_code=404,
            detail="这个文件已经过期或后端重启过了，请重新上传一次",
        )
    try:
        result = import_excel.inspect_sheet_columns(
            stored.data, payload.sheet, payload.header_row
        )
    except import_excel.ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "file": _file_meta(stored), **result}


@router.post("/preview")
def preview(payload: ImportPreviewIn, scope: Scope = Depends(get_scope)):
    """按映射标准化成预览行；不写库。"""
    stored = import_store.get(payload.file_id, scope.user_id)
    if stored is None:
        raise HTTPException(
            status_code=404,
            detail="这个文件已经过期或后端重启过了，请重新上传一次",
        )

    mapping = {key: getattr(payload.mapping, key) for key in payload.mapping.model_fields}
    defaults = {
        "direction": payload.defaults.direction,
        "status": payload.defaults.status,
        "category": payload.defaults.category,
    }
    try:
        result = import_excel.build_preview(
            stored.data,
            sheet_name=payload.sheet,
            header_row=payload.header_row,
            mapping=mapping,
            defaults=defaults,
            platform=payload.platform or None,
            filename=stored.filename,
        )
    except import_excel.ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    rows = result["rows"]
    # 先套用当前用户自己的分类记忆（命中的行会把分类预填进去、来源标成 memory）；
    # 这一步不写库、不调用任何模型，只影响预览里显示的分类。
    with db.connect() as conn:
        memory = category_memory.apply_to_rows(conn, scope.user_id, rows)
    total = len(rows)
    page = rows[payload.offset : payload.offset + payload.limit]
    return {
        "ok": True,
        "file": _file_meta(stored),
        "sheet": result["sheet"],
        "header_row": result["header_row"],
        "headers": result["headers"],
        "mapping": result["mapping"],
        "defaults": result["defaults"],
        "missing_required": result["missing_required"],
        "counts": result["counts"],
        "rows": page,
        "total_rows": total,
        "offset": payload.offset,
        "limit": payload.limit,
        "has_more": payload.offset + len(page) < total,
        "memory": {
            "applied": memory["applied"],
            "exact": memory["exact"],
            "merchant": memory["merchant"],
            "note": (
                "有几行用到了你自己的分类记忆，分类已经预填；改不改由你决定。"
                if memory["applied"]
                else "这次没有命中你的分类记忆。"
            ),
        },
        "writes_ledger": False,
        "message": "以上只是预览，还没有写进账单。",
    }


@router.post("/discard")
def discard(file_id: str, scope: Scope = Depends(get_scope)):
    """取消导入：把暂存的文件丢掉（不涉及账本）。"""
    removed = import_store.drop(file_id, scope.user_id)
    return {
        "ok": True,
        "removed": removed,
        "message": "已丢弃这个上传文件，账单没有任何改动。" if removed else "这个文件已经不在暂存里了。",
    }


@router.get("/samples")
def samples():
    """列出模拟样例文件（文件名与界面都会标明是模拟数据）。"""
    items: list[dict] = []
    if SAMPLES_DIR.exists():
        for path in sorted(SAMPLES_DIR.glob("*.xlsx")):
            items.append(
                {
                    "name": path.name,
                    "size_bytes": path.stat().st_size,
                    "is_demo": True,
                    "note": "模拟数据，用来熟悉导入流程，不是任何人的真实账单",
                }
            )
    return {
        "ok": True,
        "items": items,
        "note": "这些文件是我们自己编的模拟账单，不是支付宝官方导出的样例。",
    }


@router.get("/samples/{name}")
def download_sample(name: str):
    target = (SAMPLES_DIR / name).resolve()
    if not SAMPLES_DIR.resolve() in target.parents or not target.is_file() or target.suffix.lower() != ".xlsx":
        raise HTTPException(status_code=404, detail="这个样例文件不存在")
    return FileResponse(
        target,
        filename=target.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.get("/status")
def status(scope: Scope = Depends(get_scope)):
    """暂存区状态：给"数据设置"页看清楚有没有残留上传文件。"""
    return {"ok": True, **import_store.stats(scope.user_id), "does_not_write_ledger": True}

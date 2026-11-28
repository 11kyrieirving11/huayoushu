"""阶段 2B：确认导入的 HTTP 接口。

两个动作：
- `POST /api/import/check`：把"用户挑选/修改过的预览"重新校验一遍，给出重复、冲突、
  余额归属建议和预算影响。**这一步不写账本**，但会把结果存进 `import_batches`，
  所以刷新页面、甚至重启后端之后还能看到这次检查。
- `POST /api/import/commit`：带幂等键确认导入。一个事务里重新校验并写入，
  任何一步出问题整批回滚。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import db
from ..schemas import ImportCheckIn, ImportCommitIn
from ..services import import_commit, import_store
from ..services.scope import Scope, get_scope
from ..services.import_excel import ImportFileError

router = APIRouter(prefix="/api/import", tags=["import"])

_EXPIRED = "这个文件已经过期或后端重启过了，请重新上传一次"


@router.post("/check")
def check_import(payload: ImportCheckIn, scope: Scope = Depends(get_scope)):
    # 暂存文件绑定上传者：别人拿到 file_id 也读不到这份文件
    stored = import_store.get(payload.file_id, scope.user_id)
    if stored is None:
        raise HTTPException(status_code=410, detail=_EXPIRED)

    params = payload.model_dump()
    with db.connect() as conn:
        try:
            summary = import_commit.build_check(conn, stored, params, user_id=scope.user_id)
            saved = import_commit.save_check(conn, stored, params, summary, user_id=scope.user_id)
        except ImportFileError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except import_commit.ImportCheckError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "ok": True,
        "check_id": saved["check_id"],
        "check_key": saved["check_key"],
        "status": saved["status"],
        "reused": saved["reused"],
        "summary": saved["summary"],
        "writes_ledger": False,
        "message": "以上是检查结果，还没有写进账本。确认无误后再点「确认导入」。",
    }


@router.post("/commit")
def commit_import(payload: ImportCommitIn, scope: Scope = Depends(get_scope)):
    try:
        result = import_commit.commit_with_lock(
            payload.check_id, payload.client_request_id, user_id=scope.user_id
        )
    except import_commit.ImportExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except import_commit.ImportAlreadyCommitted as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (import_commit.ImportCheckError, ImportFileError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.get("/batches")
def list_import_batches(
    limit: int = Query(default=10, ge=1, le=50), scope: Scope = Depends(get_scope)
):
    with db.connect() as conn:
        items = import_commit.list_batches(conn, limit, scope.user_id)
    return {"ok": True, "items": items}


@router.get("/batches/{check_id}")
def get_import_batch(check_id: int, scope: Scope = Depends(get_scope)):
    with db.connect() as conn:
        batch = import_commit.get_batch(conn, check_id, scope.user_id)
    if not batch:
        raise HTTPException(status_code=404, detail="找不到这次导入记录")
    return {"ok": True, "batch": batch}

"""账单记录接口：手动录入、修改、删除（阶段 2 的 Excel/截图确认也复用这些函数）。"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import db
from ..schemas import BulkCategoryIn, TransactionIn, TransactionPatch
from ..services import category_memory
from ..services import plans as plans_service
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api", tags=["transactions"])

_UNSET = object()

# 每条私有数据都带 user_id；列表、归属判断、关联购买一律按当前用户过滤。
# 三个占位符都填同一个 user_id（子查询里出现两次 + JOIN 条件一次），顺序不能换。
_LIST_SQL = """
SELECT t.*, p.id AS purchase_id, p.name AS purchase_name,
       (SELECT f.excluded
          FROM transaction_flags f
         WHERE f.tx_id = t.id
           AND f.plan_id = (SELECT MAX(id) FROM plans WHERE user_id IS ?)
           AND f.snapshot_tx_id IS (SELECT snapshot_tx_id FROM plans
                                     WHERE user_id IS ? ORDER BY id DESC LIMIT 1)
         LIMIT 1) AS ownership_excluded
  FROM transactions t
  LEFT JOIN purchases p ON p.transaction_id = t.id AND p.user_id IS ?
"""


def _list_params(user_id):
    return (user_id, user_id, user_id)


def _row_with_purchase(conn, tx_id: int, user_id=None):
    return db.fetch_one(
        conn, _LIST_SQL + " WHERE t.id = ? AND t.user_id IS ?", (*_list_params(user_id), tx_id, user_id)
    )


def insert_transaction(
    conn,
    *,
    trade_date: str,
    amount_cents: int,
    direction: str,
    status: str,
    merchant: str,
    category: str,
    source: str,
    note: str = "",
    external_id: str | None = None,
    is_demo: int = 0,
    client_request_id: str | None = None,
    snapshot_excluded: int | None = None,
    external_platform: str | None = None,
    import_batch_id: int | None = None,
    import_row_no: int | None = None,
    trade_time: str | None = None,
    product: str = "",
    nature: str = "other",
    category_source: str = "default",
    category_reason: str = "",
    user_id: int | None = None,
) -> tuple[int, bool]:
    """插入一笔记录；同一 client_request_id 只会成功一次。

    返回 (transaction_id, created)。
    """
    if client_request_id:
        existing = db.fetch_one(
            conn,
            "SELECT id FROM transactions WHERE client_request_id = ? AND user_id IS ?",
            (client_request_id, user_id),
        )
        if existing:
            return int(existing["id"]), False

    ts = db.now_iso()
    try:
        cursor = conn.execute(
            """
            INSERT INTO transactions
                (trade_date, trade_time, amount_cents, direction, status, merchant, product,
                 nature, category, category_source, category_reason, source,
                 external_id, note, is_demo, client_request_id, snapshot_excluded,
                 external_platform, import_batch_id, import_row_no,
                 created_at, updated_at, user_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                trade_date,
                trade_time,
                amount_cents,
                direction,
                status,
                merchant,
                product,
                nature,
                category,
                category_source,
                category_reason,
                source,
                external_id,
                note,
                is_demo,
                client_request_id,
                snapshot_excluded,
                external_platform,
                import_batch_id,
                import_row_no,
                ts,
                ts,
                user_id,
            ),
        )
    except sqlite3.IntegrityError:
        # 并发下的兜底：唯一键冲突说明另一个请求刚插入了同一笔
        if client_request_id:
            existing = db.fetch_one(
                conn,
                "SELECT id FROM transactions WHERE client_request_id = ? AND user_id IS ?",
                (client_request_id, user_id),
            )
            if existing:
                return int(existing["id"]), False
        raise
    return int(cursor.lastrowid), True


def _apply_snapshot_override(conn, tx_id: int, value: int | None, user_id=None) -> None:
    """把"这笔算不算已包含在余额里"记到当前计划 + 当前快照名下。

    没有计划时退回旧字段（账单本身），这样用户先记账、后建计划也不会丢这个判断。
    """
    plan = db.fetch_one(
        conn, "SELECT id, snapshot_tx_id FROM plans WHERE user_id IS ? ORDER BY id DESC LIMIT 1", (user_id,)
    )
    if plan:
        plans_service.set_flag(conn, tx_id, int(plan["id"]), plan["snapshot_tx_id"], value)
    else:
        conn.execute(
            "UPDATE transactions SET snapshot_excluded = ? WHERE id = ?",
            (value, tx_id),
        )


@router.get("/transactions")
def list_transactions(
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    scope: Scope = Depends(get_scope),
):
    user_id = scope.user_id
    with db.connect() as conn:
        total = db.fetch_one(
            conn, "SELECT COUNT(*) AS c FROM transactions WHERE user_id IS ?", (user_id,)
        )["c"]
        rows = db.fetch_all(
            conn,
            _LIST_SQL + " WHERE t.user_id IS ? ORDER BY t.trade_date DESC, t.id DESC LIMIT ? OFFSET ?",
            (*_list_params(user_id), user_id, limit, offset),
        )
        summary = db.fetch_one(
            conn,
            """
            SELECT
              COALESCE(SUM(CASE WHEN direction='expense' AND status='success' THEN amount_cents END), 0) AS expense,
              COALESCE(SUM(CASE WHEN direction='refund'  AND status='success' THEN amount_cents END), 0) AS refund,
              COALESCE(SUM(CASE WHEN direction='income'  AND status='success' THEN amount_cents END), 0) AS income,
              COALESCE(SUM(CASE
                WHEN status='success' AND (
                  direction='transfer' OR
                  (nature='transfer' AND direction IN ('expense', 'income'))
                ) THEN amount_cents END), 0) AS transfer,
              COUNT(*) AS count
            FROM transactions
            WHERE user_id IS ?
            """,
            (user_id,),
        )
    return {
        "ok": True,
        "items": rows,
        "total": total,
        "offset": offset,
        "limit": limit,
        "summary": summary,
    }


@router.post("/transactions")
def create_transaction(payload: TransactionIn, scope: Scope = Depends(get_scope)):
    # 方向选"退款"时，性质默认记成"退款"（= 消费退款）。
    # 用户如果明确选了红包/转账，就按选的记，那些退回不会抵扣消费。
    nature = payload.nature
    if payload.direction == "refund" and nature in ("consumption", ""):
        nature = "refund"
    with db.connect() as conn:
        tx_id, created = insert_transaction(
            conn,
            trade_date=payload.trade_date,
            amount_cents=payload.amount_cents,
            direction=payload.direction,
            status=payload.status,
            merchant=payload.merchant,
            category=payload.category,
            source="manual",
            note=payload.note,
            client_request_id=payload.client_request_id,
            product=payload.product,
            nature=nature,
            category_source="user",
            category_reason="手动录入",
            user_id=scope.user_id,
        )
        if payload.snapshot_excluded is not None:
            _apply_snapshot_override(conn, tx_id, int(payload.snapshot_excluded), scope.user_id)
        row = _row_with_purchase(conn, tx_id, scope.user_id)
    return {
        "ok": True,
        "created": created,
        "item": row,
        "message": "已记录这笔账单" if created else "这笔记录已经存在，没有重复保存",
    }


@router.patch("/transactions/{tx_id}")
def update_transaction(tx_id: int, payload: TransactionPatch, scope: Scope = Depends(get_scope)):
    fields: list[str] = []
    values: list[object] = []
    # exclude_unset：没传的字段不动；snapshot_excluded 单独处理（它现在按计划记在 transaction_flags 里）
    snapshot_value: object = _UNSET
    data = payload.model_dump(exclude_unset=True)
    # 把方向改成"退款"却没同时指定性质时，性质跟着记成"退款"（= 消费退款）。
    # 否则这笔会停在"性质待确认"，看起来像程序漏算了。
    if data.get("direction") == "refund" and "nature" not in data:
        data["nature"] = "refund"
    for key, value in data.items():
        if key == "snapshot_excluded":
            snapshot_value = value
            continue
        if value is None:
            continue
        if key == "merchant":
            value = (value or "").strip()
        fields.append(f"{key} = ?")
        values.append(value)
        if key == "category":
            # 用户手改分类：来源记成"你手动选的"，原因清空（旧理由已经不对了）
            fields.append("category_source = ?")
            values.append("user")
            fields.append("category_reason = ?")
            values.append("")

    with db.connect() as conn:
        # 别人的记录一律当作"不存在"，不泄露它到底存不存在
        existing = db.fetch_one(
            conn,
            "SELECT id, merchant, product FROM transactions WHERE id = ? AND user_id IS ?",
            (tx_id, scope.user_id),
        )
        if not existing:
            raise HTTPException(status_code=404, detail="这笔记录不存在，可能已经被删除")
        if not fields and snapshot_value is _UNSET:
            raise HTTPException(status_code=400, detail="没有需要修改的内容")
        if fields:
            fields.append("updated_at = ?")
            values.append(db.now_iso())
            values.append(tx_id)
            conn.execute(f"UPDATE transactions SET {', '.join(fields)} WHERE id = ?", tuple(values))
        if snapshot_value is not _UNSET:
            _apply_snapshot_override(
                conn, tx_id, None if snapshot_value is None else int(snapshot_value), scope.user_id
            )
        # 用户手改分类 = 明确的决定，记进本人分类记忆（「其他」是兜底值，不算决定）
        if data.get("category"):
            category_memory.confirm_from_transaction(
                conn,
                scope.user_id,
                merchant=existing["merchant"],
                product=existing["product"],
                category=data["category"],
                source="manual",
            )
        row = _row_with_purchase(conn, tx_id, scope.user_id)
    return {"ok": True, "item": row, "message": "修改已保存"}


@router.post("/transactions/bulk-category")
def bulk_set_category(payload: BulkCategoryIn, scope: Scope = Depends(get_scope)):
    """批量改分类/性质（给导入后的「其他」记录用）：一次事务，要么全成，要么全不动。"""
    now = db.now_iso()
    sets: list[str] = ["updated_at = ?"]
    values: list[object] = [now]
    if payload.category:
        sets[:0] = ["category = ?", "category_source = 'user'", "category_reason = ''"]
        values.insert(0, payload.category)
    if payload.nature:
        sets.insert(0, "nature = ?")
        values.insert(0, payload.nature)
    with db.connect() as conn:
        rows = [
            row
            for row in conn.execute(
                f"SELECT id, merchant, product FROM transactions"
                f" WHERE id IN ({','.join('?' * len(payload.ids))}) AND user_id IS ?",
                (*payload.ids, scope.user_id),
            ).fetchall()
        ]
        existing = [row["id"] for row in rows]
        if not existing:
            raise HTTPException(status_code=404, detail="这些记录都不存在了，刷新一下页面再试")
        conn.execute(
            f"UPDATE transactions SET {', '.join(sets)}"
            f" WHERE id IN ({','.join('?' * len(existing))}) AND user_id IS ?",
            (*values, *existing, scope.user_id),
        )
        # 批量改分类也是"用户明确的决定"：逐条按各自的商户/商品记进记忆
        if payload.category:
            for row in rows:
                category_memory.confirm_from_transaction(
                    conn,
                    scope.user_id,
                    merchant=row["merchant"],
                    product=row["product"],
                    category=payload.category,
                    source="manual",
                )
    missing = len(payload.ids) - len(existing)
    parts = []
    if payload.category:
        parts.append(f"分类改成「{payload.category}」")
    if payload.nature:
        parts.append(f"性质改成「{payload.nature}」")
    message = f"已把 {len(existing)} 笔记录的" + "、".join(parts)
    if missing:
        message += f"（有 {missing} 笔已经不存在，跳过了）"
    return {"ok": True, "updated": len(existing), "skipped": missing, "message": message}


@router.delete("/transactions/{tx_id}")
def delete_transaction(tx_id: int, scope: Scope = Depends(get_scope)):
    """硬删除：删完即从所有统计中消失（余额是重算的，不存在残留）。"""
    with db.connect() as conn:
        row = db.fetch_one(
            conn, "SELECT id, source FROM transactions WHERE id = ? AND user_id IS ?", (tx_id, scope.user_id)
        )
        if not row:
            raise HTTPException(status_code=404, detail="这笔记录不存在，可能已经被删除")
        purchase = db.fetch_one(
            conn,
            "SELECT id, name FROM purchases WHERE transaction_id = ? AND user_id IS ?",
            (tx_id, scope.user_id),
        )
        conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
        if purchase:
            conn.execute(
                "UPDATE purchases SET status='cancelled', transaction_id=NULL, decided_at=? WHERE id=?",
                (db.now_iso(), purchase["id"]),
            )
    message = "记录已删除，预算统计已重新计算"
    if purchase:
        message = f"记录已删除，同时把购买分析「{purchase['name']}」标记为已撤销"
    return {"ok": True, "message": message, "cancelled_purchase_id": purchase["id"] if purchase else None}

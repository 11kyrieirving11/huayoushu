"""购买分析接口：预览不改账本；确认购买才写入，并且可以重复点、可以撤销。"""

from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from .. import db
from ..schemas import PurchaseConfirmIn, PurchasePreviewIn
from ..services import plans as plan_service
from ..services.budget import analyze_purchase
from ..services.scope import Scope, get_scope
from .transactions import insert_transaction

router = APIRouter(prefix="/api", tags=["purchases"])


def _analyze(conn, payload: PurchasePreviewIn, user_id=None) -> dict:
    ctx = plan_service.context(conn, user_id)
    item = {
        "price_cents": payload.price_cents,
        "category": payload.category,
        "purpose": payload.purpose,
        "urgency": payload.urgency,
        "has_alternative": payload.has_alternative,
        "name": payload.name,
        "planned_date": payload.planned_date,
    }
    result = analyze_purchase(
        ctx["budget"],
        ctx["plan_row"],
        ctx["necessary"],
        ctx["category_budgets"],
        item,
        ctx["transactions"],
    )
    return {"ok": True, "analysis": result, "budget": ctx["budget"]}


@router.post("/purchases/preview")
def preview_purchase(payload: PurchasePreviewIn, scope: Scope = Depends(get_scope)):
    with db.connect() as conn:
        return _analyze(conn, payload, scope.user_id)


@router.post("/purchases/confirm")
def confirm_purchase(payload: PurchaseConfirmIn, scope: Scope = Depends(get_scope)):
    """确认已购买：写一笔实际支出 + 一条购买记录，整体成功或整体失败。

    幂等：同一个 client_request_id 无论点多少次，只会记一笔账。
    """
    with db.connect() as conn:
        existing = db.fetch_one(
            conn,
            "SELECT * FROM purchases WHERE client_request_id = ? AND user_id IS ?",
            (payload.client_request_id, scope.user_id),
        )
        if existing:
            tx = (
                db.fetch_one(
                    conn,
                    "SELECT * FROM transactions WHERE id = ? AND user_id IS ?",
                    (existing["transaction_id"], scope.user_id),
                )
                if existing["transaction_id"]
                else None
            )
            budget = plan_service.context(conn, scope.user_id)["budget"]
            return {
                "ok": True,
                "created": False,
                "message": "这笔购买之前已经确认过了，没有重复记账",
                "purchase": existing,
                "transaction": tx,
                "budget": budget,
            }

        analysis = _analyze(conn, payload, scope.user_id)["analysis"]
        purchase_date = payload.purchase_date or plan_service.today()

        try:
            tx_id, tx_created = insert_transaction(
                conn,
                trade_date=purchase_date,
                amount_cents=payload.price_cents,
                direction="expense",
                status="success",
                merchant=payload.name,
                category=payload.category,
                source="purchase_confirm",
                note="购买分析确认",
                client_request_id=f"purchase-tx:{payload.client_request_id}",
                user_id=scope.user_id,
            )
            ts = db.now_iso()
            cursor = conn.execute(
                """
                INSERT INTO purchases
                    (plan_id, name, price_cents, purpose, urgency, has_alternative, category,
                     planned_date, status, analysis_json, transaction_id, purchase_date,
                     is_demo, client_request_id, created_at, decided_at, user_id)
                VALUES (?,?,?,?,?,?,?,?,'bought',?,?,?,0,?,?,?,?)
                """,
                (
                    analysis.get("plan_id"),
                    payload.name,
                    payload.price_cents,
                    payload.purpose,
                    payload.urgency,
                    1 if payload.has_alternative else 0,
                    payload.category,
                    payload.planned_date,
                    json.dumps(analysis, ensure_ascii=False),
                    tx_id,
                    purchase_date,
                    payload.client_request_id,
                    ts,
                    ts,
                    scope.user_id,
                ),
            )
            purchase_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError:
            existing = db.fetch_one(
                conn,
                "SELECT * FROM purchases WHERE client_request_id = ? AND user_id IS ?",
                (payload.client_request_id, scope.user_id),
            )
            if existing:
                budget = plan_service.context(conn, scope.user_id)["budget"]
                return {
                    "ok": True,
                    "created": False,
                    "message": "这笔购买之前已经确认过了，没有重复记账",
                    "purchase": existing,
                    "transaction": None,
                    "budget": budget,
                }
            raise HTTPException(status_code=409, detail="这笔购买正在被重复提交，请刷新页面后查看记录")

        purchase = db.fetch_one(
            conn, "SELECT * FROM purchases WHERE id = ? AND user_id IS ?", (purchase_id, scope.user_id)
        )
        tx = db.fetch_one(
            conn, "SELECT * FROM transactions WHERE id = ? AND user_id IS ?", (tx_id, scope.user_id)
        )
        budget = plan_service.context(conn, scope.user_id)["budget"]

    return {
        "ok": True,
        "created": True,
        "message": "已记账，预算和概览都按这笔支出重新算过了",
        "purchase": purchase,
        "transaction": tx,
        "analysis": analysis,
        "budget": budget,
    }


@router.get("/purchases")
def list_purchases(limit: int = 50, scope: Scope = Depends(get_scope)):
    with db.connect() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT * FROM purchases WHERE user_id IS ? ORDER BY id DESC LIMIT ?",
            (scope.user_id, limit),
        )
    for row in rows:
        try:
            row["analysis"] = json.loads(row.pop("analysis_json") or "{}")
        except Exception:
            row["analysis"] = {}
    return {"ok": True, "items": rows}


@router.post("/purchases/{purchase_id}/cancel")
def cancel_purchase(purchase_id: int, scope: Scope = Depends(get_scope)):
    """撤销购买：删掉对应的支出记录，并把这条分析标记为已撤销。"""
    with db.connect() as conn:
        purchase = db.fetch_one(
            conn, "SELECT * FROM purchases WHERE id = ? AND user_id IS ?", (purchase_id, scope.user_id)
        )
        if not purchase:
            raise HTTPException(status_code=404, detail="这条购买记录不存在")
        if purchase["status"] == "cancelled":
            return {"ok": True, "changed": False, "message": "这条购买已经撤销过了", "budget": plan_service.context(conn, scope.user_id)["budget"]}

        if purchase["transaction_id"]:
            conn.execute(
                "DELETE FROM transactions WHERE id = ? AND user_id IS ?",
                (purchase["transaction_id"], scope.user_id),
            )
        conn.execute(
            "UPDATE purchases SET status='cancelled', transaction_id=NULL, decided_at=? WHERE id=? AND user_id IS ?",
            (db.now_iso(), purchase_id, scope.user_id),
        )
        budget = plan_service.context(conn, scope.user_id)["budget"]
    return {
        "ok": True,
        "changed": True,
        "message": "购买已撤销，那笔支出已从账单删除，统计已恢复",
        "budget": budget,
    }

"""计划的读取、保存与预算上下文装配。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

from .. import db
from ..schemas import PlanIn
from .budget import compute_budget


def today() -> str:
    return date.today().isoformat()


def get_plan(conn, user_id: int | None = None) -> dict[str, Any] | None:
    """当前用户"生效的那一份计划"。

    开发环境匿名使用时 user_id 是 None，查询走 `IS ?`，正好匹配 user_id IS NULL 的旧数据，
    所以单人流程与以前的语义完全一致。
    """
    return db.fetch_one(
        conn,
        "SELECT * FROM plans WHERE user_id IS ? ORDER BY id DESC LIMIT 1",
        (user_id,),
    )


def get_necessary(conn, plan_id: int | None) -> list[dict[str, Any]]:
    if not plan_id:
        return []
    return db.fetch_all(
        conn,
        "SELECT * FROM necessary_items WHERE plan_id = ? ORDER BY sort_order, id",
        (plan_id,),
    )


def get_category_budgets(conn, plan_id: int | None) -> list[dict[str, Any]]:
    if not plan_id:
        return []
    return db.fetch_all(
        conn,
        "SELECT * FROM category_budgets WHERE plan_id = ? ORDER BY id",
        (plan_id,),
    )


def get_all_transactions(conn, user_id: int | None = None) -> list[dict[str, Any]]:
    return db.fetch_all(
        conn,
        "SELECT * FROM transactions WHERE user_id IS ? ORDER BY trade_date DESC, id DESC",
        (user_id,),
    )


def get_transactions_for(conn, plan_id: int | None, user_id: int | None = None) -> list[dict[str, Any]]:
    return get_all_transactions(conn, user_id)


def load_flags(conn, plan_id: int | None, snapshot_tx_id: int | None) -> dict[int, int]:
    """这份计划、这个快照下，用户对某几笔"算不算已包含在余额里"的判断。

    只认快照水位一致的那些：重新填了余额（水位变了）之后，旧判断自动失效，
    回到程序按规则判断——否则换了口径会拿旧结论套新数据。
    """
    if not plan_id:
        return {}
    rows = db.fetch_all(
        conn,
        "SELECT tx_id, snapshot_tx_id, excluded FROM transaction_flags WHERE plan_id = ?",
        (plan_id,),
    )
    flags: dict[int, int] = {}
    for row in rows:
        stored = row["snapshot_tx_id"]
        if stored == snapshot_tx_id:
            flags[int(row["tx_id"])] = int(row["excluded"])
    return flags


def set_flag(conn, tx_id: int, plan_id: int, snapshot_tx_id: int | None, excluded: int | None,
             updated_at: str | None = None) -> None:
    """写一条判断。excluded=None 表示"回到自动判断"，把这条删掉。"""
    if excluded is None:
        conn.execute(
            "DELETE FROM transaction_flags WHERE tx_id = ? AND plan_id = ?",
            (tx_id, plan_id),
        )
        return
    conn.execute(
        "INSERT INTO transaction_flags (tx_id, plan_id, snapshot_tx_id, excluded, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(tx_id, plan_id) DO UPDATE SET "
        "snapshot_tx_id = excluded.snapshot_tx_id, "
        "excluded = excluded.excluded, "
        "updated_at = excluded.updated_at",
        (tx_id, plan_id, snapshot_tx_id, int(excluded), updated_at or db.now_iso()),
    )


def _attach_flags(plan: dict[str, Any] | None, transactions: list[dict[str, Any]],
                  flags: dict[int, int]) -> None:
    for tx in transactions:
        # budget 只认这一个键：有判断就用判断，没有就是 None（按规则自动算）
        tx["ownership_excluded"] = flags.get(int(tx["id"])) if tx.get("id") is not None else None


def context(conn, user_id: int | None = None) -> dict[str, Any]:
    """当前预算上下文：计划、必要支出、分类预算、预算计算结果。

    所有查询都带 user_id：这是"服务端按登录用户过滤"的唯一入口，
    页面上的隐藏不算数。
    """
    plan = get_plan(conn, user_id)
    necessary = get_necessary(conn, plan["id"] if plan else None)
    budgets = get_category_budgets(conn, plan["id"] if plan else None)
    transactions = get_transactions_for(conn, plan["id"] if plan else None, user_id)
    flags = load_flags(conn, plan["id"] if plan else None, plan.get("snapshot_tx_id") if plan else None)
    _attach_flags(plan, transactions, flags)
    result = compute_budget(plan, necessary, budgets, transactions, today())
    return {
        "plan_row": plan,
        "necessary": necessary,
        "category_budgets": budgets,
        "transactions": transactions,
        "budget": result,
    }


def _same_basis(existing: dict[str, Any] | None, payload: PlanIn) -> bool:
    """判断这次保存是否改了「计钱基准」——只有基准变了才刷新快照时刻。"""
    if not existing:
        return False
    return (
        existing["mode"] == payload.mode
        and int(existing["opening_cents"]) == int(payload.opening_cents)
        and existing["baseline_date"] == payload.baseline_date
        and int(existing["include_baseline_day"]) == (1 if payload.include_baseline_day else 0)
        and existing["start_date"] == payload.start_date
    )


def next_snapshot(
    existing: dict[str, Any] | None,
    payload: PlanIn,
    ts: str | None = None,
    max_tx_id: int | None = None,
) -> dict[str, Any]:
    """余额口径要记一份"快照"，供基线日当天的记录分新旧。

    快照有两个部分：
    - snapshot_at：微秒级时间，只用于展示与排查（秒级时间分不清同秒先后）；
    - snapshot_tx_id：保存那一刻账本里最大的交易 id（"序号水位"）。
      id 大于它的记录 = 保存余额之后才录入的新支出，必须扣；
      id 小于等于它的记录 = 保存前就在账本里，已体现在余额里，不能重复扣。

    - 全额口径：不需要快照，两个字段都返回 None。
    - 余额口径且计钱基准没变：沿用旧快照，避免把今天已经扣过的支出又退回去。
    - 基准变了（改余额/改基线日/改含当天/改开始日）：用新的时间与水位。
    """
    if payload.mode != "remaining":
        return {"snapshot_at": None, "snapshot_tx_id": None}
    if _same_basis(existing, payload) and existing and (
        existing.get("snapshot_at") or existing.get("snapshot_tx_id") is not None
    ):
        return {
            "snapshot_at": existing.get("snapshot_at"),
            "snapshot_tx_id": existing.get("snapshot_tx_id"),
        }
    return {
        "snapshot_at": ts or db.now_iso(),
        "snapshot_tx_id": 0 if max_tx_id is None else int(max_tx_id),
    }


def max_tx_id(conn, user_id: int | None = None) -> int:
    """当前账本里最大的交易 id（作为余额快照的"序号水位"）。"""
    row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS max_id FROM transactions WHERE user_id IS ?",
        (user_id,),
    ).fetchone()
    return int(row["max_id"] or 0)


def save_plan(conn, payload: PlanIn, user_id: int | None = None) -> int:
    """整份替换：每个用户只有一份生效计划，保存时连必要支出和分类预算一起重写。"""
    ts = db.now_iso()
    existing = get_plan(conn, user_id)
    focus_json = json.dumps(payload.focus_categories, ensure_ascii=False)
    snapshot = next_snapshot(existing, payload, ts, max_tx_id(conn, user_id))
    snapshot_at = snapshot["snapshot_at"]
    snapshot_tx_id = snapshot["snapshot_tx_id"]

    if existing:
        plan_id = existing["id"]
        conn.execute(
            """
            UPDATE plans SET mode=?, start_date=?, end_date=?, baseline_date=?,
                   include_baseline_day=?, opening_cents=?, savings_goal_cents=?,
                   buffer_cents=?, focus_categories=?, snapshot_at=?, snapshot_tx_id=?,
                   is_demo=0, updated_at=?
             WHERE id=? AND user_id IS ?
            """,
            (
                payload.mode,
                payload.start_date,
                payload.end_date,
                payload.baseline_date,
                1 if payload.include_baseline_day else 0,
                payload.opening_cents,
                payload.savings_goal_cents,
                payload.buffer_cents,
                focus_json,
                snapshot_at,
                snapshot_tx_id,
                ts,
                plan_id,
                user_id,
            ),
        )
        conn.execute("DELETE FROM necessary_items WHERE plan_id = ?", (plan_id,))
        conn.execute("DELETE FROM category_budgets WHERE plan_id = ?", (plan_id,))
    else:
        cursor = conn.execute(
            """
            INSERT INTO plans (mode, start_date, end_date, baseline_date, include_baseline_day,
                               opening_cents, savings_goal_cents, buffer_cents, focus_categories,
                               snapshot_at, snapshot_tx_id, is_demo, created_at, updated_at, user_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)
            """,
            (
                payload.mode,
                payload.start_date,
                payload.end_date,
                payload.baseline_date,
                1 if payload.include_baseline_day else 0,
                payload.opening_cents,
                payload.savings_goal_cents,
                payload.buffer_cents,
                focus_json,
                snapshot_at,
                snapshot_tx_id,
                ts,
                ts,
                user_id,
            ),
        )
        plan_id = int(cursor.lastrowid)

    for index, item in enumerate(payload.necessary):
        conn.execute(
            "INSERT INTO necessary_items (plan_id, name, category, amount_cents, sort_order) VALUES (?,?,?,?,?)",
            (plan_id, item.name, item.category, item.amount_cents, index),
        )
    for item in payload.category_budgets:
        conn.execute(
            "INSERT INTO category_budgets (plan_id, category, amount_cents) VALUES (?,?,?)",
            (plan_id, item.category, item.amount_cents),
        )
    return plan_id


def plan_from_payload(
    payload: PlanIn,
    plan_id: int | None = None,
    snapshot_at: str | None = None,
    snapshot_tx_id: int | None = None,
) -> dict[str, Any]:
    """把待保存的参数组装成 compute_budget 需要的字典（用于"保存前预览"）。"""
    return {
        "id": plan_id or 0,
        "mode": payload.mode,
        "start_date": payload.start_date,
        "end_date": payload.end_date,
        "baseline_date": payload.baseline_date,
        "include_baseline_day": 1 if payload.include_baseline_day else 0,
        "opening_cents": payload.opening_cents,
        "savings_goal_cents": payload.savings_goal_cents,
        "buffer_cents": payload.buffer_cents,
        "focus_categories": json.dumps(payload.focus_categories, ensure_ascii=False),
        "snapshot_at": snapshot_at,
        "snapshot_tx_id": snapshot_tx_id,
        "is_demo": 0,
    }


def month_range(offset: int = 0) -> tuple[str, str]:
    """当前月份（可偏移）的第一天与最后一天。"""
    first = date.today().replace(day=1)
    year, month = first.year, first.month + offset
    while month > 12:
        month -= 12
        year += 1
    while month < 1:
        month += 12
        year -= 1
    start = date(year, month, 1)
    next_month = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    end = next_month - timedelta(days=1)
    return start.isoformat(), end.isoformat()

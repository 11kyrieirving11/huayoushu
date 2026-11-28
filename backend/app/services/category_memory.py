"""个人分类记忆（阶段 3B.1）。

这个模块只管一件事：**记住用户自己明确做过的分类决定**，下次遇到同一个
「商户 + 商品」时把它预填回去，省得用户一条一条改。

几条硬规则（代码里都对应着实现，不要为了"聪明"改掉）：

1. 只有用户明确的决定才写记忆：手动改分类、确认 AI 候选、导入预览里明确改过
   并提交成功的行。Excel 原始分类、平台映射、程序规则、AI 未确认的猜测都不写。
2. 匹配只用保守规范化后的**完全相等**：去首尾空格、合并连续空格、英文小写、
   常见全角标点转半角。**不做**模糊匹配、不做子串、不做相似度。
3. 记忆按 user_id 隔离，身份一律来自服务端会话；这里每个函数的第一个参数就是
   user_id，没有"不按用户过滤"的分支。
4. 记忆分两种键：
   - merchant_product：商户 + 商品，完整命中时可以自动预填；
   - merchant：只有商户（商品名缺失时兜底），预填后必须让用户选择
     「采用 / 修改 / 本次不采用」，不能冒充成"商户 + 商品精确匹配"。
5. 命中记忆不会回写历史账单，也不会自动扩散到同一批次的其他行。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Iterable

from .. import db
from ..categories import CATEGORIES, DEFAULT_CATEGORY

SCOPE_MERCHANT_PRODUCT = "merchant_product"
SCOPE_MERCHANT = "merchant"

# 本机单人模式（development 未登录）没有 user_id，但记忆表要能存。
# 约定用 0 作为"本机这个人"的编号：真实账号 id 都 ≥ 1，所以不会串到别人身上，
# 唯一约束（user_id + scope + 两个键）也照样生效。trial/test 环境未登录会被挡在登录页，
# 根本走不到这里，因此不会出现"0 号用户"混进多用户数据的问题。
SINGLE_USER_ID = 0


def _uid(user_id: int | None) -> int:
    return SINGLE_USER_ID if user_id is None else int(user_id)

SCOPE_LABELS = {
    SCOPE_MERCHANT_PRODUCT: "商户 + 商品",
    SCOPE_MERCHANT: "只有商户",
}

SOURCE_LABELS = {
    "manual": "你手动改的",
    "ai_confirmed": "你确认过的 AI 候选",
    "import_confirmed": "导入时你确认的",
}

# 分类来源（账单上的 category_source）里代表"记忆"的那一个。
SOURCE_MEMORY = "memory"

# 只统一"常见标点"，不做任何语义处理。
_PUNCT_MAP = {
    "，": ",", "。": ".", "、": ",", "；": ";", "：": ":",
    "？": "?", "！": "!", "（": "(", "）": ")", "【": "[", "】": "]",
    "《": "<", "》": ">", "“": '"', "”": '"', "‘": "'", "’": "'",
    "—": "-", "－": "-", "–": "-", "‐": "-", "−": "-",
    "／": "/", "＼": "\\", "＆": "&", "＠": "@", "％": "%",
    "＋": "+", "＝": "=", "～": "~", "・": " ", "·": " ", "　": " ",
}
_FULLWIDTH_DIGITS = {chr(0xFF10 + i): str(i) for i in range(10)}
_FULLWIDTH_LETTERS = {chr(0xFF21 + i): chr(0x41 + i) for i in range(26)}
_FULLWIDTH_LETTERS.update({chr(0xFF41 + i): chr(0x61 + i) for i in range(26)})


def normalize_key(text: Any) -> str:
    """保守规范化：去首尾空格、合并连续空格、英文小写、常见标点转半角。

    不做同义词、不做去括号内容、不做子串 —— 宁可不命中，也不要张冠李戴。
    """
    if text is None:
        return ""
    value = str(text)
    out: list[str] = []
    for char in value:
        if char in _PUNCT_MAP:
            out.append(_PUNCT_MAP[char])
        elif char in _FULLWIDTH_DIGITS:
            out.append(_FULLWIDTH_DIGITS[char])
        elif char in _FULLWIDTH_LETTERS:
            out.append(_FULLWIDTH_LETTERS[char])
        else:
            out.append(char)
    joined = "".join(out).casefold()
    # 合并连续空白（含上面的全角空格转换结果）
    return " ".join(joined.split())


def keys_for(merchant: Any, product: Any) -> tuple[str, str]:
    return normalize_key(merchant), normalize_key(product)


def _row_to_rule(row: sqlite3.Row | dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    return {
        "id": int(data["id"]),
        "scope": data["scope"],
        "scope_label": SCOPE_LABELS.get(data["scope"], data["scope"]),
        "merchant": data["merchant_raw"],
        "product": data["product_raw"],
        "merchant_key": data["merchant_key"],
        "product_key": data["product_key"],
        "category": data["category"],
        "source": data["source"],
        "source_label": SOURCE_LABELS.get(data["source"], data["source"]),
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
    }


def list_rules(conn: sqlite3.Connection, user_id: int | None) -> list[dict[str, Any]]:
    """当前用户的全部记忆，最近更新的排在前面。"""
    rows = conn.execute(
        "SELECT * FROM category_memory WHERE user_id IS ?"
        " ORDER BY updated_at DESC, id DESC",
        (_uid(user_id),),
    ).fetchall()
    return [rule for rule in (_row_to_rule(row) for row in rows) if rule]


def get_rule(conn: sqlite3.Connection, user_id: int | None, rule_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM category_memory WHERE id = ? AND user_id IS ?", (rule_id, _uid(user_id))
    ).fetchone()
    return _row_to_rule(row)


def find_for(
    conn: sqlite3.Connection,
    user_id: int | None,
    merchant: Any,
    product: Any,
) -> dict[str, Any] | None:
    """先找「商户 + 商品」精确命中，再退到「只有商户」。都没有就返回 None。"""
    merchant_key, product_key = keys_for(merchant, product)
    if not merchant_key:
        return None
    if product_key:
        row = conn.execute(
            "SELECT * FROM category_memory WHERE user_id IS ? AND scope = ?"
            " AND merchant_key = ? AND product_key = ?",
            (_uid(user_id), SCOPE_MERCHANT_PRODUCT, merchant_key, product_key),
        ).fetchone()
        found = _row_to_rule(row)
        if found:
            return found
    row = conn.execute(
        "SELECT * FROM category_memory WHERE user_id IS ? AND scope = ?"
        " AND merchant_key = ? AND product_key = ''",
        (_uid(user_id), SCOPE_MERCHANT, merchant_key),
    ).fetchone()
    return _row_to_rule(row)


def upsert_rule(
    conn: sqlite3.Connection,
    user_id: int | None,
    *,
    merchant: Any,
    product: Any,
    category: str,
    source: str = "manual",
    now: str | None = None,
) -> dict[str, Any] | None:
    """按「商户（+ 商品）」写一条记忆。

    - 有商品名 → 写 merchant_product；
    - 没有商品名 → 写 merchant 级。
    分类为空或在九类之外时返回 None（不写"其他"这种兜底值，那不是决定）。
    """
    if category not in CATEGORIES or category == DEFAULT_CATEGORY:
        return None
    merchant_key, product_key = keys_for(merchant, product)
    if not merchant_key:
        return None
    scope = SCOPE_MERCHANT_PRODUCT if product_key else SCOPE_MERCHANT
    if not product_key:
        product_key = ""
    stamp = now or db.now_iso()
    conn.execute(
        "INSERT INTO category_memory"
        " (user_id, scope, merchant_key, product_key, merchant_raw, product_raw,"
        "  category, source, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (user_id, scope, merchant_key, product_key) DO UPDATE SET"
        "  category = excluded.category,"
        "  source = excluded.source,"
        "  merchant_raw = excluded.merchant_raw,"
        "  product_raw = excluded.product_raw,"
        "  updated_at = excluded.updated_at",
        (
            _uid(user_id),
            scope,
            merchant_key,
            product_key,
            (str(merchant or "")).strip()[:80],
            (str(product or "")).strip()[:80],
            category,
            source if source in SOURCE_LABELS else "manual",
            stamp,
            stamp,
        ),
    )
    row = conn.execute(
        "SELECT * FROM category_memory WHERE user_id IS ? AND scope = ?"
        " AND merchant_key = ? AND product_key = ?",
        (_uid(user_id), scope, merchant_key, product_key),
    ).fetchone()
    return _row_to_rule(row)


def update_rule(
    conn: sqlite3.Connection, user_id: int | None, rule_id: int, category: str
) -> dict[str, Any] | None:
    """改一条记忆的分类。改不动（不存在/不属于当前用户）就返回 None。"""
    if category not in CATEGORIES:
        return None
    now = db.now_iso()
    cursor = conn.execute(
        "UPDATE category_memory SET category = ?, source = 'manual', updated_at = ?"
        " WHERE id = ? AND user_id IS ?",
        (category, now, rule_id, _uid(user_id)),
    )
    if cursor.rowcount == 0:
        return None
    return get_rule(conn, user_id, rule_id)


def delete_rule(conn: sqlite3.Connection, user_id: int | None, rule_id: int) -> bool:
    cursor = conn.execute(
        "DELETE FROM category_memory WHERE id = ? AND user_id IS ?", (rule_id, _uid(user_id))
    )
    return cursor.rowcount > 0


def clear_all(conn: sqlite3.Connection, user_id: int | None) -> int:
    cursor = conn.execute("DELETE FROM category_memory WHERE user_id IS ?", (_uid(user_id),))
    return cursor.rowcount


def memory_summary(conn: sqlite3.Connection, user_id: int | None) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT scope, COUNT(*) AS n FROM category_memory WHERE user_id IS ? GROUP BY scope",
        (_uid(user_id),),
    ).fetchall()
    by_scope = {row["scope"]: int(row["n"]) for row in rows}
    return {
        "total": sum(by_scope.values()),
        "by_scope": {
            SCOPE_MERCHANT_PRODUCT: by_scope.get(SCOPE_MERCHANT_PRODUCT, 0),
            SCOPE_MERCHANT: by_scope.get(SCOPE_MERCHANT, 0),
        },
        "by_scope_label": {
            "total": sum(by_scope.values()),
            "merchant_product": by_scope.get(SCOPE_MERCHANT_PRODUCT, 0),
            "merchant": by_scope.get(SCOPE_MERCHANT, 0),
        },
    }


def _memory_block(rule: dict[str, Any]) -> dict[str, Any]:
    """给行数据挂的"记忆命中"说明，前端据此显示标签与选项。"""
    exact = rule["scope"] == SCOPE_MERCHANT_PRODUCT
    return {
        "rule_id": rule["id"],
        "scope": rule["scope"],
        "scope_label": rule["scope_label"],
        "category": rule["category"],
        "source": rule["source"],
        "source_label": rule["source_label"],
        "merchant_key": rule["merchant_key"],
        "product_key": rule["product_key"],
        "updated_at": rule["updated_at"],
        "exact": exact,
        # 商户级命中的文案要和"精确匹配"区分开，别让用户以为是同一件事
        "label": "商户+商品的记忆" if exact else "这个商户以前的分类",
        "hint": (
            "你以前给这个商户的这个商品定过分类。"
            if exact
            else "这次没有商品名（或这个商品还没有单独的记忆），用的是这个商户以前的分类，请确认要不要采用。"
        ),
        "needs_confirm": not exact,
    }


def apply_to_rows(
    conn: sqlite3.Connection,
    user_id: int | None,
    rows: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """给导入预览的行挂上记忆（原地修改 rows）。

    只处理"用户没有明确改过"的行（values.category_source == 'user' 的跳过）；
    命中后把分类预填进去，并把 category_source 标成 memory，方便界面显示来源。
    返回 {"applied": n, "exact": n, "merchant": n, "rows": {row_no: memory_block}}。
    """
    applied = 0
    exact_count = 0
    merchant_count = 0
    by_row: dict[int, dict[str, Any]] = {}
    cache: dict[tuple[str, str], dict[str, Any] | None] = {}

    for row in rows:
        values = row.get("values") or {}
        if values.get("category_source") == "user":
            continue
        merchant = values.get("merchant")
        product = values.get("product")
        cache_key = keys_for(merchant, product)
        if not cache_key[0]:
            continue
        if cache_key not in cache:
            cache[cache_key] = find_for(conn, user_id, merchant, product)
        rule = cache[cache_key]
        if not rule:
            continue
        block = _memory_block(rule)
        values["category"] = rule["category"]
        values["category_source"] = SOURCE_MEMORY
        values["category_reason"] = "按你以前给这个商户定的分类"
        row["memory"] = block
        row_no = row.get("row_no")
        if isinstance(row_no, int):
            by_row[row_no] = block
        applied += 1
        if block["exact"]:
            exact_count += 1
        else:
            merchant_count += 1

    return {
        "applied": applied,
        "exact": exact_count,
        "merchant": merchant_count,
        "rows": by_row,
    }


def lookup_many(
    conn: sqlite3.Connection,
    user_id: int | None,
    items: Iterable[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """给 AI 猜分类用：按 item["i"] 返回命中的记忆，命中的不再发给模型。"""
    hits: dict[int, dict[str, Any]] = {}
    cache: dict[tuple[str, str], dict[str, Any] | None] = {}
    for item in items:
        key = keys_for(item.get("merchant"), item.get("product"))
        if not key[0]:
            continue
        if key not in cache:
            cache[key] = find_for(conn, user_id, item.get("merchant"), item.get("product"))
        rule = cache[key]
        if rule:
            hits[int(item["i"])] = _memory_block(rule)
    return hits


def confirm_from_transaction(
    conn: sqlite3.Connection,
    user_id: int | None,
    *,
    merchant: Any,
    product: Any,
    category: str,
    source: str = "manual",
) -> dict[str, Any] | None:
    """用户明确改了一笔账单的分类 → 顺手更新记忆。

    由 transactions 路由在**用户手动修改**（PATCH / 批量改分类）时调用；
    导入提交时走 `import` 专用的 source，保证"导入成功后才写"。
    """
    return upsert_rule(
        conn, user_id, merchant=merchant, product=product, category=category, source=source
    )

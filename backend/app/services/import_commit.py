"""阶段 2B：把"检查过的预览"变成真实账单。

分工很明确，方便以后换界面：
- `import_excel` 只负责"把文件读成行"，完全不知道账本长什么样；
- `import_store` 只在内存里保管原始文件（不落磁盘）；
- 这个模块负责判断：重复、冲突、余额归属、预算影响，以及整批原子写入；
- 路由层只做 HTTP 与错误码。

几条铁律：
1. 前端的 `action` / `issues` / 金额分 一律不采信，只当"用户输入"重新校验；
2. 金额始终是整数分，由后端从用户输入的"元"重新解析；
3. 去重只认「来源平台 + 原始交易编号」；没有编号时只提示"疑似"，由用户决定；
4. 归属判断按「计划 + 余额快照」生效，换快照（重新填余额）后旧判断自动失效；
5. 整批要么全写进去，要么一条都不写（BEGIN IMMEDIATE + 出错回滚）。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from .. import config, db
from ..money import MoneyError, parse_yuan_to_cents
from . import category_memory, import_excel, import_store
from . import plans as plans_service
from .budget import compute_budget

PLATFORM_LABELS = {
    "alipay": "支付宝",
    "wechat": "微信",
    "other": "其他平台",
    "unknown": "不确定来源",
}

PLATFORM_NOTES = {
    "alipay": "按交易订单号去重；只和同样标为支付宝的记录比。",
    "wechat": "按交易单号去重；只和同样标为微信的记录比。",
    "other": "只在这个来源内部比编号，不和其他平台混在一起。",
    "unknown": "只和「不确定来源」的记录比编号——宁可提示你确认，也不把不同平台的同号当成同一笔。",
}

# 单个批次最多 5000 行：逐行判定 + 写库，比"解析上限 1 万行"更保守
MAX_COMMIT_ROWS = 5000

STATUS_LABELS = {
    "new": "可以导入",
    "duplicate": "重复",
    "conflict": "冲突",
    "suspected": "疑似重复",
    "invalid": "待处理",
    "skip": "跳过",
}


class ImportCheckError(ValueError):
    """检查阶段的业务错误（消息直接给用户看）。"""


class ImportExpired(LookupError):
    """原始文件已经不在内存里了（重启或过期）。"""


class ImportAlreadyCommitted(RuntimeError):
    """同一批已经用另一个请求键导入过了。"""


# ---------------------------------------------------------------- 小工具


def platform_label(key: str) -> str:
    return PLATFORM_LABELS.get(key, PLATFORM_LABELS["unknown"])


def normalize_merchant(value: str | None) -> str:
    """只做最基本的归一：去掉首尾空白、压缩中间空白、转小写。

    不做"饿了么 = 淘宝"这种联想——猜错了会变成"把两笔真实消费当成一笔"。
    """
    text = (value or "").strip().lower()
    return " ".join(text.split())


def _fingerprint(values: dict[str, Any]) -> tuple:
    return (
        str(values.get("trade_date") or ""),
        int(values.get("amount_cents") or 0),
        str(values.get("direction") or ""),
        normalize_merchant(values.get("merchant")),
    )


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def check_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


@contextmanager
def atomic_conn() -> Iterator[sqlite3.Connection]:
    """写整批时用的连接：一开始就拿写锁，别人插不进来。"""
    conn = sqlite3.connect(str(config.DB_PATH), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------- 重算与判定


def _apply_edits(rows: list[dict[str, Any]], edits: dict[int, Any]) -> list[dict[str, Any]]:
    """把用户改过的值重新校验一遍，得到"服务端版本"的行。

    `edits` 的键是行号，值带 trade_date / amount_text / direction / ...
    金额从"元"重新解析——前端算出来的分不算数。
    """
    result: list[dict[str, Any]] = []
    for row in rows:
        row = {
            "row_no": row["row_no"],
            "action": row["action"],
            "values": dict(row.get("values") or {}),
            "issues": list(row.get("issues") or []),
            "use_defaults": list(row.get("use_defaults") or []),
        }
        if row["action"] == "skip" or not row["values"]:
            result.append(row)
            continue

        edit = edits.get(row["row_no"])
        if edit is not None:
            values = row["values"]
            issues = [item for item in row["issues"] if item.get("field") != "row"]
            if edit.trade_date is not None:
                text = edit.trade_date.strip()
                if text:
                    parsed_date, parsed_time, date_issues = import_excel.parse_date_value(text)
                else:
                    parsed_date, parsed_time, date_issues = (None, None, [
                        import_excel._issue("date_missing", "error", "trade_date", "这一行没有日期，需要你补上")
                    ])
                values["trade_date"] = parsed_date
                if parsed_time:
                    values["trade_time"] = parsed_time
                issues = [item for item in issues if item.get("field") != "trade_date"] + date_issues
            if edit.trade_time is not None:
                values["trade_time"] = edit.trade_time.strip() or None
            if edit.amount_text is not None:
                text = edit.amount_text.strip()
                if text == "":
                    cents, amount_issues = None, [
                        import_excel._issue("amount_missing", "error", "amount", "这一行没有金额，无法导入")
                    ]
                else:
                    try:
                        cents = parse_yuan_to_cents(text)
                        amount_issues = []
                    except MoneyError as exc:
                        cents = None
                        amount_issues = [
                            import_excel._issue(
                                "amount_invalid", "error", "amount",
                                f"「{text}」不是一个有效金额：{exc}",
                            )
                        ]
                values["amount_cents"] = cents
                issues = [item for item in issues if item.get("field") != "amount"] + amount_issues
            if edit.direction is not None:
                parsed, direction_issues = import_excel.parse_direction_value(edit.direction)
                values["direction"] = parsed
                issues = [item for item in issues if item.get("field") != "direction"] + direction_issues
            if edit.status is not None:
                parsed, status_issues = import_excel.parse_status_value(edit.status)
                values["status"] = parsed
                issues = [item for item in issues if item.get("field") != "status"] + status_issues
            if edit.merchant is not None:
                values["merchant"] = edit.merchant.strip()[:60]
            if edit.category is not None:
                parsed, category_issues = import_excel.normalize_category_value(edit.category)
                values["category"] = parsed or import_excel.guess_category(values.get("merchant", ""))
                if parsed:
                    # 用户亲手选的分类：来源记成"你手动选的"，旧理由作废
                    values["category_source"] = "user"
                    values["category_reason"] = ""
                issues = [item for item in issues if item.get("field") != "category"] + category_issues
            if edit.product is not None:
                values["product"] = edit.product.strip()[:80]
            if edit.nature is not None:
                values["nature"] = edit.nature.strip() or "other"
            if edit.note is not None:
                values["note"] = edit.note.strip()[:120]
            if edit.external_id is not None:
                values["external_id"] = edit.external_id.strip()[:64] or None
            row["values"] = values
            row["issues"] = issues

        has_error = any(item.get("level") == "error" for item in row["issues"])
        row["action"] = "needs_fix" if has_error else "import"
        result.append(row)
    return result


def _existing_index(transactions: list[dict[str, Any]]) -> tuple[dict, dict]:
    """把账本里已有的记录整理成两张索引。

    - `by_key`：按「来源平台 + 原始交易编号」，用来判断"同一笔账单"；
    - `by_fingerprint`：按「日期 + 金额 + 方向 + 商户」，但**只收没有交易编号的记录**
      （手动记的、确认购买生成的）。导入行带编号时也要和它们比一下，
      否则"手动记过一次、又从账单导进来一次"就会变成两笔。
    """
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    by_fingerprint: dict[tuple, dict[str, Any]] = {}
    for row in transactions:
        external_id = (row.get("external_id") or "").strip()
        platform = (row.get("external_platform") or "").strip() or "unknown"
        if external_id:
            by_key.setdefault((platform, external_id), row)
            continue
        fingerprint = _fingerprint(row)
        if fingerprint[3]:
            by_fingerprint.setdefault(fingerprint, row)
    return by_key, by_fingerprint


def _brief(row: dict[str, Any]) -> dict[str, Any]:
    """给用户看的"和账本里这笔像"，只挑必要字段。"""
    return {
        "id": row.get("id"),
        "trade_date": row.get("trade_date"),
        "amount_cents": row.get("amount_cents"),
        "direction": row.get("direction"),
        "status": row.get("status"),
        "merchant": row.get("merchant"),
        "source": row.get("source"),
        "external_id": row.get("external_id"),
    }


def _diff_fields(existing: dict[str, Any], values: dict[str, Any]) -> list[str]:
    labels = {
        "trade_date": "交易日期",
        "amount_cents": "金额",
        "direction": "收支方向",
        "status": "交易状态",
    }
    changed = []
    for key, label in labels.items():
        if (existing.get(key) or "") != (values.get(key) or ""):
            changed.append(label)
    return changed


def _classify(
    values: dict[str, Any],
    platform: str,
    by_key: dict,
    by_fingerprint: dict,
    seen_ids: set,
    seen_fingerprints: dict,
) -> dict[str, Any]:
    """判断这一行和账本、和文件内部有没有重复。

    返回 {"status": new|duplicate|conflict|suspected, "basis": {...}}
    """
    external_id = (values.get("external_id") or "").strip()
    if external_id:
        key = (platform, external_id)
        if key in seen_ids:
            return {
                "status": "conflict",
                "basis": {
                    "kind": "duplicate_in_file",
                    "reason": f"这份文件里出现了两次相同的交易编号「{external_id}」",
                },
            }
        existing = by_key.get(key)
        if existing is not None:
            changed = _diff_fields(existing, values)
            if not changed:
                return {
                    "status": "duplicate",
                    "basis": {
                        "kind": "same_external_id",
                        "reason": f"账本里已经有编号「{external_id}」的同一笔",
                        "existing": _brief(existing),
                    },
                }
            return {
                "status": "conflict",
                "basis": {
                    "kind": "same_external_id_diff",
                    "reason": f"编号「{external_id}」在账本里已经有一笔，但{('、'.join(changed))}对不上",
                    "existing": _brief(existing),
                    "changed_fields": changed,
                },
            }
        seen_ids.add(key)
        # 有编号也可能是"手动记过一次"的同一笔：和没有编号的记录比一下日期金额商户
        fingerprint = _fingerprint(values)
        if fingerprint[3]:
            loose = by_fingerprint.get(fingerprint)
            if loose is not None:
                return {
                    "status": "suspected",
                    "basis": {
                        "kind": "same_fingerprint_manual",
                        "reason": "日期、金额、方向、商户和账本里一笔没有编号的记录相同，很可能是同一笔（比如之前手动记过）",
                        "existing": _brief(loose),
                    },
                }
        return {"status": "new", "basis": {}}

    fingerprint = _fingerprint(values)
    if fingerprint[3]:
        if fingerprint in seen_fingerprints:
            return {
                "status": "conflict",
                "basis": {
                    "kind": "duplicate_in_file_fingerprint",
                    "reason": "这份文件里有两行日期、金额、方向、商户都一样（可能是两笔真实消费，也可能是重复导出了一次）",
                    "first_row_no": seen_fingerprints[fingerprint],
                },
            }
        existing = by_fingerprint.get(fingerprint)
        if existing is not None:
            return {
                "status": "suspected",
                "basis": {
                    "kind": "same_fingerprint",
                    "reason": "日期、金额、方向、商户都和账本里的一笔相同，但没有交易编号可以确定",
                    "existing": _brief(existing),
                },
            }
        seen_fingerprints[fingerprint] = None

    return {"status": "new", "basis": {}}


def _ownership_default(plan: dict[str, Any] | None, values: dict[str, Any]) -> tuple[int | None, str]:
    """按当前口径给这一行一个默认归属（只是建议，用户能改）。"""
    if not plan:
        return None, "还没有预算计划，导入后先只进账本，不参与余额扣减。"
    if plan["mode"] != "remaining":
        return None, "全额口径：期初已经包含这笔钱，导入后正常计入支出。"
    baseline = plan["baseline_date"]
    trade_date = str(values.get("trade_date") or "")
    if not trade_date:
        return None, "没有日期，无法判断是否已包含在余额里。"
    if trade_date < baseline:
        return 1, f"交易日期早于你填余额的基线日（{baseline}），已包含在当时填的余额里。"
    if trade_date == baseline:
        return 1, (
            f"交易日期正好是基线日（{baseline}）：默认认为它已经体现在你填的余额里，"
            "如果这笔是填完余额之后才发生的，取消勾选让它扣款。"
        )
    return 0, f"交易日期在基线日（{baseline}）之后，是余额之后的新支出，正常扣款。"


def _budget_with_rows(
    ctx: dict[str, Any],
    included: list[dict[str, Any]],
) -> dict[str, Any]:
    """"如果真的把这些行写进账本，预算会长什么样"。

    用真实预算函数重算一遍，而不是另写一套近似公式——两套算法迟早会对不上。
    """
    plan = ctx["plan_row"]
    transactions = list(ctx["transactions"])
    if plan is None:
        return {"has_plan": False}
    max_id = max([int(row.get("id") or 0) for row in transactions] or [0])
    now = db.now_iso()
    for offset, item in enumerate(included, start=1):
        values = item["values"]
        transactions.append(
            {
                "id": max_id + offset,
                "trade_date": values.get("trade_date"),
                "trade_time": values.get("trade_time"),
                "amount_cents": values.get("amount_cents"),
                "direction": values.get("direction"),
                "status": values.get("status"),
                "merchant": values.get("merchant") or "",
                "product": values.get("product") or "",
                "category": values.get("category") or "其他",
                "category_source": values.get("category_source") or "default",
                "category_reason": values.get("category_reason") or "",
                # 性质必须一起带上，否则红包/转账退回在预览里会被当成消费退款，
                # 「导入前预览」和「导入后账本」就会算出两个不同的可用资金。
                "nature": values.get("nature") or "other",
                "source": "excel",
                "external_id": values.get("external_id"),
                "external_platform": item.get("platform"),
                "note": "",
                "is_demo": 0,
                "client_request_id": None,
                "snapshot_excluded": None,
                "ownership_excluded": item.get("excluded"),
                "created_at": now,
                "updated_at": now,
            }
        )
    return compute_budget(
        plan,
        ctx["necessary"],
        ctx["category_budgets"],
        transactions,
        plans_service.today(),
    )


def _budget_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    if not before.get("has_plan") or not after.get("has_plan"):
        return {"has_plan": False}
    before_totals = before["totals"]
    after_totals = after["totals"]
    return {
        "has_plan": True,
        "spent_before_cents": before_totals["spent_cents"],
        "spent_after_cents": after_totals["spent_cents"],
        "available_before_cents": before_totals["available_cents"],
        "available_after_cents": after_totals["available_cents"],
        "expense_added_cents": max(
            0, after_totals["expense_cents"] - before_totals["expense_cents"]
        ),
        "refund_added_cents": max(0, after_totals["refund_cents"] - before_totals["refund_cents"]),
        "would_overspend": after_totals["available_cents"] < 0,
    }


def _plan_brief(plan: dict[str, Any] | None) -> dict[str, Any] | None:
    if not plan:
        return None
    return {
        "id": plan["id"],
        "mode": plan["mode"],
        "mode_label": plan.get("mode_label", ""),
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "baseline_date": plan["baseline_date"],
        "include_baseline_day": int(plan["include_baseline_day"]),
        "snapshot_tx_id": plan.get("snapshot_tx_id"),
        "snapshot_at": plan.get("snapshot_at"),
    }


# ---------------------------------------------------------------- 检查（不写账本）


def build_check(
    conn: sqlite3.Connection,
    stored: import_store.StoredFile,
    params: dict[str, Any],
    *,
    ctx: dict[str, Any] | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """按"文件 + 解析参数 + 用户改过的行"算出完整检查结果。不写任何账单。"""
    preview = import_excel.build_preview(
        stored.data,
        sheet_name=params["sheet"],
        header_row=int(params["header_row"]),
        mapping=params["mapping"],
        defaults=params.get("defaults") or {},
        # 关键：检查阶段必须沿用用户选的平台，否则「不计收支」「/」这类只有平台
        # 上下文才解释得通的写法会被判成解析失败（支付宝的账户存取、微信的提现充值）。
        platform=params.get("platform") or None,
        filename=stored.filename,
    )
    if preview["missing_required"]:
        raise ImportCheckError(
            "还缺必填的列：" + "、".join(preview["missing_required"]) + "。请回到上一步把列选全。"
        )
    preview.setdefault(
        "file",
        {
            "file_id": stored.file_id,
            "filename": stored.filename,
            "size_bytes": stored.size_bytes,
            "sha256": stored.sha256,
        },
    )
    return build_check_from_preview(conn, preview, params, ctx=ctx, user_id=user_id)


def build_check_from_preview(
    conn: sqlite3.Connection,
    preview: dict[str, Any],
    params: dict[str, Any],
    *,
    ctx: dict[str, Any] | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Excel 与截图两条入口共用这一段。

    输入是「预览行 + 用户决定」，输出是检查结果；**两次调用都不会写账单**。
    截图入口的 preview 由 `image_import.build_preview_from_rows()` 拼出来，
    字段形状与 `import_excel.build_preview()` 一致，所以去重、冲突、余额归属、
    预算影响这些规则两边完全一样。
    """
    editable = [row for row in preview["rows"] if row["action"] != "skip"]
    if len(editable) > MAX_COMMIT_ROWS:
        raise ImportCheckError(
            f"这份文件有 {len(editable)} 行可以导入，超过单批 {MAX_COMMIT_ROWS} 行的上限。"
            "请拆成几次导入。"
        )

    edits = {int(item["row_no"]): _Edit(item) for item in params.get("edits") or []}
    rows = _apply_edits(preview["rows"], edits)
    # 用户改过的行优先（category_source == "user"），其余行才套用本人分类记忆。
    # 这一步只改内存里的 preview，不写库；真正写入发生在 commit。
    memory_stats = category_memory.apply_to_rows(conn, user_id, rows)

    ctx = ctx or plans_service.context(conn, user_id)
    plan = ctx["plan_row"]
    by_key, by_fingerprint = _existing_index(ctx["transactions"])
    seen_ids: set = set()
    seen_fingerprints: dict = {}

    excluded_rows = {int(value) for value in params.get("excluded_rows") or []}
    include_rows = {int(value) for value in params.get("include_rows") or []}
    ownership = {
        int(item["row_no"]): int(item["excluded"]) for item in params.get("ownership") or []
    }
    platform = params.get("platform") or "unknown"

    detailed: list[dict[str, Any]] = []
    totals = {
        "rows": len(rows),
        "parsed": 0,
        "skipped": 0,
        "invalid": 0,
        "new": 0,
        "duplicate": 0,
        "conflict": 0,
        "suspected": 0,
        "included": 0,
        "excluded": 0,
    }
    amounts = {
        "included_expense_cents": 0,
        "included_income_cents": 0,
        "included_refund_cents": 0,
        "included_transfer_cents": 0,
    }

    for row in rows:
        action = row["action"]
        values = row["values"] or {}
        entry: dict[str, Any] = {
            "row_no": row["row_no"],
            "values": values,
            "issues": row["issues"],
            "use_defaults": row.get("use_defaults") or [],
        }
        if action == "skip":
            totals["rows"] += 0
            totals["skipped"] += 1
            entry.update({"status": "skip", "status_label": STATUS_LABELS["skip"], "include": False})
            detailed.append(entry)
            continue

        totals["parsed"] += 1
        if action == "needs_fix":
            totals["invalid"] += 1
            entry.update(
                {"status": "invalid", "status_label": STATUS_LABELS["invalid"], "include": False}
            )
            detailed.append(entry)
            continue

        classification = _classify(values, platform, by_key, by_fingerprint, seen_ids, seen_fingerprints)
        status = classification["status"]
        totals[status] += 1
        excluded, ownership_note = _ownership_default(plan, values)
        if row["row_no"] in ownership:
            wanted = ownership[row["row_no"]]
            trade_date = str(values.get("trade_date") or "")
            before_baseline = (
                plan is not None
                and plan["mode"] == "remaining"
                and trade_date
                and trade_date < str(plan["baseline_date"])
            )
            if before_baseline and wanted == 0:
                # 基线日之前的消费已经体现在"当前剩余"里了，再算一次就是重复扣款。
                # 这种情况不给改，只把原因写清楚。
                ownership_note = (
                    "这笔在基线日之前，已经包含在你填的余额里，不能再扣一次。"
                    "如果真的没包含，请回到预算页重新填写当前余额。"
                )
            else:
                excluded = wanted
                ownership_note = "这是你自己改的归属。"

        if status == "new":
            include = row["row_no"] not in excluded_rows
        elif status in ("duplicate", "conflict", "suspected"):
            include = status != "duplicate" and row["row_no"] in include_rows
            if status == "duplicate":
                include = False
        else:  # pragma: no cover - 只可能是上面几种
            include = False

        if include:
            totals["included"] += 1
            direction = values.get("direction")
            cents = int(values.get("amount_cents") or 0)
            if direction == "expense":
                amounts["included_expense_cents"] += cents
            elif direction == "income":
                amounts["included_income_cents"] += cents
            elif direction == "refund":
                amounts["included_refund_cents"] += cents
            elif direction == "transfer":
                amounts["included_transfer_cents"] += cents
        else:
            totals["excluded"] += 1

        entry.update(
            {
                "status": status,
                "status_label": STATUS_LABELS[status],
                "include": include,
                "basis": classification["basis"],
                "memory": row.get("memory"),
                "ownership": {
                    "applies": plan is not None and plan["mode"] == "remaining",
                    "excluded": excluded,
                    "note": ownership_note,
                },
            }
        )
        detailed.append(entry)

    included_rows = [item for item in detailed if item["include"]]
    for item in included_rows:
        item["platform"] = platform

    after = _budget_with_rows(ctx, included_rows)
    budget_delta = _budget_delta(ctx["budget"], after)

    ownership_rows = [
        item
        for item in detailed
        if item.get("ownership", {}).get("applies") and item["status"] in ("new", "conflict", "suspected")
    ]
    summary = {
        "file": preview.get("file")
        or {
            "file_id": "",
            "filename": preview.get("sheet") or "",
            "size_bytes": 0,
            "sha256": "",
        },
        "source": params.get("source") or "excel",
        "sheet": preview["sheet"],
        "header_row": preview["header_row"],
        "headers": preview["headers"],
        "platform": {"key": platform, "label": platform_label(platform), "note": PLATFORM_NOTES[platform]},
        "plan": _plan_brief(plan),
        "totals": totals,
        "amounts": amounts,
        "ownership": {
            "applies": plan is not None and plan["mode"] == "remaining",
            "rows": len(ownership_rows),
            "excluded_default": sum(
                1 for item in ownership_rows if item["ownership"]["excluded"] == 1
            ),
            "note": (
                "余额口径：默认把基线日及之前的消费当作「已包含在你填的余额里」，只对基线日之后的消费扣款。"
                if plan is not None and plan["mode"] == "remaining"
                else "当前不是余额口径，全部按全额口径计入支出。"
            ),
        },
        "budget": budget_delta,
        "memory": {
            "applied": memory_stats["applied"],
            "exact": memory_stats["exact"],
            "merchant": memory_stats["merchant"],
            "note": (
                "有几行用到了你自己的分类记忆（分类已预填）。"
                "「商户+商品」是精确命中；「这个商户以前的分类」请确认要不要采用。"
                if memory_stats["applied"]
                else "这次没有命中你的分类记忆。"
            ),
        },
        "budget_before": {
            "spent_cents": ctx["budget"].get("totals", {}).get("spent_cents"),
            "available_cents": ctx["budget"].get("totals", {}).get("available_cents"),
            "free_cents": ctx["budget"].get("allocation", {}).get("free_cents"),
        },
        "rows": detailed,
        "limits": {"max_commit_rows": MAX_COMMIT_ROWS},
    }
    return summary


class _Edit:
    """把 schema 里的编辑对象转成"读得舒服"的小包装。"""

    __slots__ = ("trade_date", "trade_time", "amount_text", "direction", "status",
                 "merchant", "product", "category", "nature", "note", "external_id")

    def __init__(self, item: dict[str, Any]):
        self.trade_date = item.get("trade_date")
        self.trade_time = item.get("trade_time")
        self.amount_text = item.get("amount_text")
        self.direction = item.get("direction")
        self.status = item.get("status")
        self.merchant = item.get("merchant")
        self.product = item.get("product")
        self.category = item.get("category")
        self.nature = item.get("nature")
        self.note = item.get("note")
        self.external_id = item.get("external_id")


# ---------------------------------------------------------------- 检查结果落库


def save_check(
    conn: sqlite3.Connection,
    stored: import_store.StoredFile,
    params: dict[str, Any],
    summary: dict[str, Any],
    user_id: int | None = None,
) -> dict[str, Any]:
    """把检查结果存进 import_batches（幂等：同一份检查只有一条）。"""
    # 幂等键要包含"文件这份上传 + 当时的账本状态"：
    # 同一份文件隔一会儿再检查一次，账本里可能已经多了几笔，结论必须重算，不能复用旧的。
    ledger = db.fetch_one(
        conn,
        "SELECT COALESCE(MAX(id), 0) AS max_id, COUNT(*) AS count FROM transactions"
        " WHERE user_id IS ?",
        (user_id,),
    )
    digest_payload = {
        "user_id": user_id,
        "file_id": stored.file_id,
        "file_sha256": stored.sha256,
        "ledger": {"max_tx_id": ledger["max_id"], "count": ledger["count"]},
        "sheet": params["sheet"],
        "header_row": int(params["header_row"]),
        "platform": params.get("platform"),
        "mapping": params.get("mapping"),
        "defaults": params.get("defaults"),
        "edits": params.get("edits") or [],
        "excluded_rows": sorted(params.get("excluded_rows") or []),
        "include_rows": sorted(params.get("include_rows") or []),
        "ownership": sorted(
            ((item.get("row_no"), item.get("excluded")) for item in params.get("ownership") or []),
            key=lambda pair: (pair[0] or 0, pair[1] or 0),
        ),
    }
    digest = check_digest(digest_payload)
    existing = db.fetch_one(
        conn,
        "SELECT * FROM import_batches WHERE check_key = ? AND user_id IS ?",
        (digest, user_id),
    )
    if existing:
        stored_summary = json.loads(existing["summary_json"])
        return {
            "check_id": existing["id"],
            "check_key": digest,
            "status": existing["status"],
            "summary": stored_summary,
            "reused": True,
        }

    cursor = conn.execute(
        """
        INSERT INTO import_batches
            (file_id, filename, file_sha256, sheet, header_row, platform,
             request_json, summary_json, check_key, status, created_at, user_id, source)
        VALUES (?,?,?,?,?,?,?,?,?, 'checked', ?, ?, ?)
        """,
        (
            stored.file_id,
            stored.filename,
            stored.sha256,
            params["sheet"],
            int(params["header_row"]),
            params.get("platform") or "unknown",
            _canonical(params),
            json.dumps(summary, ensure_ascii=False),
            digest,
            db.now_iso(),
            user_id,
            params.get("source") or "excel",
        ),
    )
    return {
        "check_id": int(cursor.lastrowid),
        "check_key": digest,
        "status": "checked",
        "summary": summary,
        "reused": False,
    }


# ---------------------------------------------------------------- 确认导入（写账本）


def _insert_row(
    conn: sqlite3.Connection,
    item: dict[str, Any],
    batch_id: int,
    row_no: int,
    user_id: int | None = None,
    source: str = "excel",
) -> int:
    from ..routers.transactions import insert_transaction  # 避免循环导入

    values = item["values"]
    # 批次层面区分 excel / image，但 transactions.source 的取值域是阶段 2 就定好的
    # （manual / excel / screenshot / purchase_confirm），所以截图这条入口写 screenshot。
    tx_source = "screenshot" if source == "image" else source
    tx_id, created = insert_transaction(
        conn,
        trade_date=values["trade_date"],
        amount_cents=int(values["amount_cents"]),
        direction=values["direction"],
        status=values["status"],
        merchant=(values.get("merchant") or "")[:60],
        product=(values.get("product") or "")[:80],
        nature=values.get("nature") or "other",
        category=values.get("category") or "其他",
        category_source=values.get("category_source") or "default",
        category_reason=(values.get("category_reason") or "")[:200],
        source=tx_source,
        note=(values.get("note") or "")[:120],
        external_id=values.get("external_id"),
        client_request_id=f"imp{batch_id}r{row_no}",
        external_platform=item.get("platform"),
        import_batch_id=batch_id,
        import_row_no=row_no,
        trade_time=values.get("trade_time"),
        user_id=user_id,
    )
    if not created:
        raise ImportCheckError(f"第 {row_no} 行已经导入过了（同一批不能写两次）。")
    return tx_id


def commit(
    conn: sqlite3.Connection, check_id: int, request_key: str, user_id: int | None = None
) -> dict[str, Any]:
    """确认导入：重新校验 → 原子写入 → 返回可查询的结果。"""
    batch = db.fetch_one(
        conn, "SELECT * FROM import_batches WHERE id = ? AND user_id IS ?", (check_id, user_id)
    )
    if not batch:
        raise ImportCheckError("找不到这次检查。请回到预览页重新点一次「检查这批账单」。")

    if batch["status"] == "committed":
        if batch["request_key"] == request_key:
            result = json.loads(batch["result_json"] or "{}")
            result["duplicate_request"] = True
            result["created"] = 0
            result["message"] = "这批账单之前已经导入过了，这次没有重复记账。"
            return result
        raise ImportAlreadyCommitted(
            "这一批已经导入过了。要再导入请重新检查一遍（重复的账单会被识别出来，不会重复记账）。"
        )

    params = json.loads(batch["request_json"])
    source = params.get("source") or ("image" if batch["source"] == "image" else "excel")
    ctx = plans_service.context(conn, user_id)
    if source == "image":
        # 截图这条入口不重新调模型：识别结果（用户改过的那些值）已经存进 request_json。
        # 这里只把「同一批行」按当前账本重新分类，效果和 Excel 重新读文件一致。
        preview = params.get("preview") or {}
        if isinstance(preview, str):
            # 截图入口把预览存成 JSON 文本（它没有原始文件可重读）
            try:
                preview = json.loads(preview)
            except json.JSONDecodeError:
                preview = {}
        if not isinstance(preview, dict) or not preview.get("rows"):
            raise ImportExpired("这次截图检查已经失效了，请回到截图导入页重新识别一次。")
        fresh = build_check_from_preview(conn, preview, params, ctx=ctx, user_id=user_id)
    else:
        stored = import_store.get(params.get("file_id", ""), user_id)
        if stored is None:
            raise ImportExpired(
                "原始文件已经不在内存里了（后端重启过，或超过了 30 分钟）。"
                "请回到「账单记录 → 从 Excel 导入」重新上传一次。"
            )
        fresh = build_check(conn, stored, params, ctx=ctx, user_id=user_id)

    # 和检查时的结论对一遍：账本可能在这期间变了（比如你在另一个标签页手动记了一笔）
    checked_rows = {int(row["row_no"]): row for row in json.loads(batch["summary_json"])["rows"]}
    included = {int(value) for value in params.get("include_rows") or []}
    excluded_rows = {int(value) for value in params.get("excluded_rows") or []}

    to_insert: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    kept_anyway: list[int] = []

    for row in fresh["rows"]:
        row_no = int(row["row_no"])
        status = row["status"]
        before = checked_rows.get(row_no, {}).get("status")
        if status in ("skip", "invalid"):
            if before not in (None, status):
                skipped.append({"row_no": row_no, "reason": "这一行现在有问题了，先没导入"})
            continue
        if status == "new":
            if row_no in excluded_rows:
                skipped.append({"row_no": row_no, "reason": "你把它排除了"})
                continue
            if before in ("duplicate", "conflict", "suspected"):
                skipped.append({"row_no": row_no, "reason": "检查之后账本变了，这一行现在能导入了，请重新检查一次"})
                continue
            to_insert.append(row)
            continue
        # duplicate / conflict / suspected
        if before == "new":
            skipped.append({"row_no": row_no, "reason": "检查之后账本里多了一笔一样的记录，先跳过它"})
            continue
        if row_no in included:
            to_insert.append(row)
            kept_anyway.append(row_no)
        else:
            skipped.append({"row_no": row_no, "reason": row["status_label"] + "（按你的选择没有导入）"})

    plan = ctx["plan_row"]
    inserted: list[dict[str, Any]] = []
    remembered = 0
    for row in to_insert:
        tx_id = _insert_row(conn, row, int(batch["id"]), int(row["row_no"]), user_id, source)
        values = row["values"] or {}
        # 只有"用户在预览里明确改过分类"的行才写记忆，而且只在整批提交成功的那次写。
        # Excel 原始分类、平台映射、规则猜出来的分类都不会进这里。
        if values.get("category_source") == "user":
            rule = category_memory.upsert_rule(
                conn,
                user_id,
                merchant=values.get("merchant"),
                product=values.get("product"),
                category=values.get("category"),
                source="import_confirmed",
            )
            if rule:
                remembered += 1
        if plan is not None and plan["mode"] == "remaining":
            # 用"复核后"的归属结论，而不是前端传来的原始数值：
            # 基线日之前的行不允许被改成"要扣"，那会重复扣历史账单。
            decision = row.get("ownership", {}).get("excluded")
            if decision is not None:
                # 导入时看到的归属建议就是这次的结论，所以默认值也要存：
                # 基线日当天、账单日期早于基线日这些情况，光靠"录入序号"是分不出来的。
                plans_service.set_flag(
                    conn, tx_id, int(plan["id"]), plan.get("snapshot_tx_id"), int(decision)
                )
        inserted.append(
            {
                "tx_id": tx_id,
                "row_no": row["row_no"],
                "trade_date": row["values"].get("trade_date"),
                "amount_cents": row["values"].get("amount_cents"),
                "direction": row["values"].get("direction"),
                "merchant": row["values"].get("merchant"),
            }
        )

    result = {
        "ok": True,
        "check_id": int(batch["id"]),
        "duplicate_request": False,
        "created": len(inserted),
        "new_count": len(inserted),
        "skipped_count": len(skipped) + sum(
            1 for row in fresh["rows"] if row["status"] == "skip"
        ),
        "conflict_count": sum(
            1 for row in fresh["rows"] if row["status"] in ("conflict", "duplicate", "suspected")
        ),
        "failed_count": 0,
        "inserted": inserted,
        "kept_anyway": kept_anyway,
        "remembered_count": remembered,
        "skipped": skipped,
        "budget_after": _budget_with_rows(ctx, [row for row in fresh["rows"] if row["include"]]),
        "message": f"已导入 {len(inserted)} 笔" + (f"，跳过 {len(skipped)} 笔" if skipped else ""),
    }
    result["budget_delta"] = _budget_delta(ctx["budget"], result["budget_after"])

    try:
        conn.execute(
            """
            UPDATE import_batches
               SET status = 'committed', request_key = ?, result_json = ?,
                   new_count = ?, skipped_count = ?, conflict_count = ?, committed_at = ?
             WHERE id = ? AND user_id IS ?
            """,
            (
                request_key,
                json.dumps(result, ensure_ascii=False),
                result["new_count"],
                result["skipped_count"],
                result["conflict_count"],
                db.now_iso(),
                int(batch["id"]),
                user_id,
            ),
        )
    except sqlite3.IntegrityError as exc:  # request_key 撞车：同一个确认键用过别的批次
        # 不在这里 rollback：外层 atomic_conn 会在异常时统一回滚，
        # 两边都回滚会让 SQLite 报 "no transaction is active"。
        raise ImportAlreadyCommitted(
            "这个确认编号已经用来导入过另一批账单了。请回到预览页重新检查一遍再确认。"
        ) from exc
    return result


def commit_with_lock(
    check_id: int, request_key: str, user_id: int | None = None
) -> dict[str, Any]:
    """整个确认过程拿一次写锁：读检查结果、复核、写入、更新批次都在一个事务里。"""
    with atomic_conn() as conn:
        return commit(conn, check_id, request_key, user_id)


def get_batch(
    conn: sqlite3.Connection, check_id: int, user_id: int | None = None
) -> dict[str, Any] | None:
    batch = db.fetch_one(
        conn, "SELECT * FROM import_batches WHERE id = ? AND user_id IS ?", (check_id, user_id)
    )
    if not batch:
        return None
    return {
        "check_id": batch["id"],
        "status": batch["status"],
        "filename": batch["filename"],
        "sheet": batch["sheet"],
        "header_row": batch["header_row"],
        "platform": batch["platform"],
        "created_at": batch["created_at"],
        "committed_at": batch["committed_at"],
        "new_count": batch["new_count"],
        "skipped_count": batch["skipped_count"],
        "conflict_count": batch["conflict_count"],
        "summary": json.loads(batch["summary_json"]),
        "result": json.loads(batch["result_json"]) if batch["result_json"] else None,
    }


def list_batches(
    conn: sqlite3.Connection, limit: int = 10, user_id: int | None = None
) -> list[dict[str, Any]]:
    rows = db.fetch_all(
        conn,
        "SELECT id, filename, sheet, platform, status, new_count, skipped_count, "
        "conflict_count, created_at, committed_at FROM import_batches"
        " WHERE user_id IS ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    )
    return rows

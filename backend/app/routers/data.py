"""数据设置接口：模型连接状态、分类清单、演示数据、清空数据。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from .. import config, db
from ..categories import CATEGORIES, CATEGORY_HINTS, URGENCY_OPTIONS
from ..schemas import ClearDataIn
from ..services import category_memory
from ..services import demo as demo_service
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api", tags=["data"])


@router.get("/meta")
def meta():
    """前端启动时读一次：分类、口径说明、应用信息。"""
    return {
        "ok": True,
        "app": {"name": config.APP_NAME, "version": config.APP_VERSION},
        "categories": [{"key": c, "hint": CATEGORY_HINTS.get(c, "")} for c in CATEGORIES],
        "urgency_options": URGENCY_OPTIONS,
        "data_policy": [
            "账单存在运行服务的这台电脑上的 SQLite 文件里，没有云同步。开发环境是单人使用、不用登录；试用和测试环境要账号登录，每个人的账单互相隔离，管理员也只看得到账号信息，看不到别人的账单明细。",
            "文本 AI 建议默认关闭：只有你在「数据设置」里明确同意之后，才会把这项功能需要的有限字段（汇总数字、少量商户或商品名、分类）发给服务端配置的模型服务商。原始 Excel 文件不会被发送，也不长期保存（只在内存里放 30 分钟）。",
            "截图识别是另一项独立的同意：同意之后，你选的那几张原图会发给配置的视觉模型服务商；没同意、撤回、或者服务端没配置图片模型时，一张都不会发送。识别成功后删原图，失败的留在本机目录里到期自动清。",
            "随时可以撤回同意；撤回、没同意、或者服务端没配置模型时，都不会调用模型。不开启 AI 时，记账、预算、统计、导入这些功能照常可用。",
            "截图识别需要先单独同意，而且只发送你选中的那几张原图；账单明细、预算和其它记录不会被一起发出去。",
            "主机管理员在技术上可以打开数据库文件，所以请不要在这台机器上保存不想让组织者看到的内容。",
            "如果以后要让多人通过公网使用，必须另外做安全审查与部署加固，不能直接拿这个原型上线。",
        ],
    }


@router.get("/stats")
def data_stats(scope: Scope = Depends(get_scope)):
    """只统计"当前登录用户自己的"数据。

    刻意**不返回数据库文件的绝对路径**：普通试用者没有理由知道服务器上的目录结构。
    数据存在哪这件事，用一句"存在运行服务的这台电脑上"说清楚就够了。
    """
    user_id = scope.user_id
    with db.connect() as conn:
        counts = db.fetch_one(
            conn,
            """
            SELECT
              (SELECT COUNT(*) FROM transactions WHERE user_id IS ?) AS transactions,
              (SELECT COUNT(*) FROM transactions WHERE is_demo = 1 AND user_id IS ?) AS demo_transactions,
              (SELECT COUNT(*) FROM plans WHERE user_id IS ?) AS plans,
              (SELECT COUNT(*) FROM purchases WHERE user_id IS ?) AS purchases,
              (SELECT COALESCE(SUM(amount_cents), 0) FROM transactions
                 WHERE direction='expense' AND status='success' AND user_id IS ?) AS expense_cents
            """,
            (user_id, user_id, user_id, user_id, user_id),
        )
    return {
        "ok": True,
        "counts": counts,
        "storage": {
            "where": "运行服务的这台电脑",
            "note": "账单保存在服务端本机的 SQLite 数据库里；主机管理员在技术上可以打开数据库文件。",
            "env": config.ENV,
            "env_label": config.ENV_LABELS.get(config.ENV, ""),
        },
    }


@router.post("/data/demo")
def load_demo(scope: Scope = Depends(get_scope)):
    try:
        with db.connect() as conn:
            result = demo_service.load_demo(conn, scope.user_id)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"ok": True, **result}


@router.post("/data/demo/remove")
def remove_demo(scope: Scope = Depends(get_scope)):
    with db.connect() as conn:
        removed = demo_service.remove_demo(conn, scope.user_id)
    return {"ok": True, "removed": removed, "message": "演示数据已移除，你自己的记录没有动。"}


@router.post("/data/clear")
def clear_data(payload: ClearDataIn, scope: Scope = Depends(get_scope)):
    """三档清空，必须输入「清空」两个字才能执行（前端还有二次确认框）。

    只清当前用户自己的数据：别人的账单、预算一条都不动，全局分类字典也不动。
    """
    user_id = scope.user_id
    with db.connect() as conn:
        if payload.scope == "bills":
            # 账单：保留预算计划和"已确认购买"的记录，避免预算被莫名清空
            deleted = conn.execute(
                "DELETE FROM transactions WHERE source <> 'purchase_confirm' AND user_id IS ?",
                (user_id,),
            ).rowcount
            # 导入批次里可能挂着已清空交易的行号，留着会让"重复导入"的判断错位
            conn.execute("DELETE FROM import_batches WHERE user_id IS ?", (user_id,))
            conn.execute(
                "DELETE FROM transaction_flags WHERE plan_id IN"
                " (SELECT id FROM plans WHERE user_id IS ?) OR tx_id NOT IN (SELECT id FROM transactions)",
                (user_id,),
            )
            message = (
                f"已清空 {deleted} 条账单记录；预算计划和已确认的购买记录保留。"
                "分类记忆也保留（「数据设置 → 分类记忆」里可以单独清除）。"
            )
        elif payload.scope == "plan":
            plan_ids = [row[0] for row in conn.execute(
                "SELECT id FROM plans WHERE user_id IS ?", (user_id,)
            )]
            deleted = len(plan_ids)
            if plan_ids:
                marks = ",".join("?" * len(plan_ids))
                conn.execute(f"DELETE FROM transaction_flags WHERE plan_id IN ({marks})", plan_ids)
                conn.execute(f"DELETE FROM necessary_items WHERE plan_id IN ({marks})", plan_ids)
                conn.execute(f"DELETE FROM category_budgets WHERE plan_id IN ({marks})", plan_ids)
                conn.execute(f"DELETE FROM plans WHERE id IN ({marks})", plan_ids)
            message = "预算计划已清空，账单记录保留。"
        else:
            plan_ids = [row[0] for row in conn.execute(
                "SELECT id FROM plans WHERE user_id IS ?", (user_id,)
            )]
            if plan_ids:
                marks = ",".join("?" * len(plan_ids))
                conn.execute(f"DELETE FROM necessary_items WHERE plan_id IN ({marks})", plan_ids)
                conn.execute(f"DELETE FROM category_budgets WHERE plan_id IN ({marks})", plan_ids)
                conn.execute(f"DELETE FROM transaction_flags WHERE plan_id IN ({marks})", plan_ids)
            conn.execute("DELETE FROM transactions WHERE user_id IS ?", (user_id,))
            conn.execute("DELETE FROM purchases WHERE user_id IS ?", (user_id,))
            conn.execute("DELETE FROM plans WHERE user_id IS ?", (user_id,))
            conn.execute("DELETE FROM import_batches WHERE user_id IS ?", (user_id,))
            # 「清空全部数据」= 回到刚安装的状态，分类记忆也算"数据"，一起清掉。
            # 只清账单那一档不清记忆：记忆是用户自己攒的偏好，不是账单本身。
            # 注意走服务层：本机单人模式（user_id 为 None）在记忆表里记成 0 号，不能直接拿 None 去比。
            category_memory.clear_all(conn, user_id)
            # 建议缓存跟着账本一起失效；但调用次数（ai_call_log）是限额依据，必须保留，
            # 否则只要清空一次账单就能把当天额度重置。
            conn.execute("DELETE FROM ai_results WHERE user_id IS ?", (user_id,))
            deleted = -1
            message = (
                "所有财务数据已清空，回到刚安装的状态。"
                "今天的 AI 调用次数不会因此重置（额度是按天算的）。"
            )
    return {"ok": True, "scope": payload.scope, "deleted": deleted, "message": message}

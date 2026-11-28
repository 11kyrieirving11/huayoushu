"""AI 建议接口（用户侧）。

所有端点都走 `get_scope`：`trial` 下未登录一律 401；额度与同意状态按当前会话用户校验。
模型不可用、未同意、额度用尽、人设被停用，都会返回**固定错误码**，
前端据此显示"AI 暂不可用 / 规则建议"，而不是假装成功。

传什么给模型也集中写在这里（`SENT_FIELDS`），方便对照隐私说明。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from .. import config
from ..db import connect
from ..schemas import AiAnalyzeIn, AiClassifyIn, AiPreferencesIn, AiPurchaseIn, AiReviewIn
from ..services import ai_client, ai_facts, ai_service, personas
from ..services.scope import Scope, get_scope

router = APIRouter(prefix="/api/ai", tags=["ai"])

# 每个功能实际发送什么字段：设置页与 README 都引用这份说明。
SENT_FIELDS: dict[str, list[str]] = {
    "consumption": [
        "统计区间、消费合计与消费退款、净消费",
        "分类金额与占比、商户名（截断到 24 字）与笔数",
        "每日消费曲线（最近 10 个有消费的日期）",
        "预算状态：可用资金、自由额度、必要预留、剩余天数",
        "数据完整性说明（有没有待确认、未分类记录）",
    ],
    "budget": [
        "计划口径与起止日期、期初金额、储蓄目标、缓冲金额",
        "必要支出项目名称、类别、金额、已花与剩余",
        "分类预算、自由额度、未分配额度",
        "重点控制类别、超额与警告",
    ],
    "purchase": [
        "商品名称（截断到 24 字）、价格、类别、用途（截断到 60 字）、紧迫程度",
        "程序算出的购买后可用资金/自由额度/类别剩余与风险等级",
        "当前预算摘要",
    ],
    "classify": [
        "你勾选的每笔记录的商户名与商品名（各截断到 24 字）",
        "金额、当前分类、交易性质",
        "命中你自己分类记忆的记录不会发出去（只发没命中的那些）",
    ],
    "review": [
        "你勾选的已分类记录的商户名与商品名（各截断到 24 字）",
        "金额与当前分类（用来判断标的对不对）",
        "只发你勾选的那几笔，不发未选中的记录",
    ],
}

NOT_SENT = [
    "原始 Excel 文件、上传缓存",
    "交易订单号、支付单号、账号标识",
    "账号密码、邀请码、Cookie / 会话令牌",
    "备注全文、其它用户的数据",
    "数据库文件路径",
]


def _fail(exc: ai_service.AIError) -> JSONResponse:
    body: dict[str, Any] = {"ok": False, "detail": exc.message, "code": exc.code}
    body.update(exc.extra)
    return JSONResponse(status_code=exc.status, content=body)


def _pref_payload(conn, scope: Scope) -> dict[str, Any]:
    pref = personas.get_pref(conn, scope.user_id)
    resolved = personas.resolve_for_user(conn, scope.user_id)
    return {
        "persona_id": pref["persona_id"],
        "consent": pref["consent"],
        "consent_at": pref["consent_at"],
        "consent_version": pref["consent_version"],
        "current_consent_version": config.AI_CONSENT_VERSION,
        "effective_persona": (
            {"id": resolved["persona"]["id"], "name": resolved["persona"]["name"],
             "version": resolved["persona"]["version"]}
            if resolved["persona"] else None
        ),
        "fell_back": resolved["fell_back"],
        "fallback_reason": resolved["reason"],
    }


@router.get("/status")
def ai_status_view(scope: Scope = Depends(get_scope)) -> dict[str, Any]:
    with connect() as conn:
        return {
            "ok": True,
            "ai": ai_client.status(),
            "preferences": _pref_payload(conn, scope),
            "quota": ai_service.quota_state(conn, scope.user_id),
            "limits": {
                "user_daily": config.AI_USER_DAILY_LIMIT,
                "global_daily": config.AI_DAILY_CALL_LIMIT,
                "concurrency": config.AI_USER_CONCURRENCY_LIMIT,
                "classify_batch": config.AI_CLASSIFY_BATCH_LIMIT,
                "cache_minutes": config.AI_CACHE_TTL_MINUTES,
            },
            "sent_fields": SENT_FIELDS,
            "not_sent": NOT_SENT,
            # 图片模型和文本模型分开配置：截图识别用它，没配置就如实说"未配置"。
            "text": {
                "configured": ai_client.is_configured(),
                "model": config.TEXT_AI_MODEL or None,
                "base_url": config.TEXT_AI_BASE_URL or None,
                "timeout_seconds": config.TEXT_AI_TIMEOUT,
                "status_text": "已配置文本模型" if ai_client.is_configured() else "未配置模型服务",
            },
            "vision": {
                "configured": config.vision_ai_configured(),
                "model": config.VISION_AI_MODEL or None,
                "timeout_seconds": config.VISION_AI_TIMEOUT,
                "status_text": (
                    "已配置图片识别模型"
                    if config.vision_ai_configured()
                    else "未配置图片识别服务（截图导入需要先配置它）"
                ),
            },
            "daily_call_limit": config.AI_DAILY_CALL_LIMIT,
        }


@router.get("/personas")
def list_personas(scope: Scope = Depends(get_scope)) -> dict[str, Any]:
    with connect() as conn:
        rows = personas.list_personas(conn, active_only=True)
        pref = personas.get_pref(conn, scope.user_id)
        return {
            "ok": True,
            "items": [personas.public_persona(row) for row in rows],
            "selected_persona_id": pref["persona_id"],
            "preferences": _pref_payload(conn, scope),
        }


@router.put("/preferences")
def update_preferences(
    payload: AiPreferencesIn, scope: Scope = Depends(get_scope)
) -> dict[str, Any]:
    with connect() as conn:
        persona_given = "persona_id" in payload.model_fields_set
        persona_id = payload.persona_id
        if persona_given and persona_id is not None:
            chosen = personas.get_active_persona(conn, persona_id)
            if not chosen:
                return JSONResponse(
                    status_code=400,
                    content={"ok": False, "code": "persona_unavailable",
                             "detail": "这个人设现在不可用（可能已停用），换一个再试。"},
                )
        personas.set_pref(
            conn,
            scope.user_id,
            persona_id=persona_id,
            persona_given=persona_given,
            consent=payload.consent,
            consent_version=config.AI_CONSENT_VERSION,
        )
        return {"ok": True, "preferences": _pref_payload(conn, scope),
                "quota": ai_service.quota_state(conn, scope.user_id)}


@router.post("/analyze")
def analyze(payload: AiAnalyzeIn, scope: Scope = Depends(get_scope)):
    try:
        with connect() as conn:
            if payload.kind == "consumption":
                result = ai_service.analyze_consumption(
                    conn, scope.user_id, start=payload.start, end=payload.end,
                    request_key=payload.request_key,
                )
            else:
                result = ai_service.analyze_budget(
                    conn, scope.user_id, request_key=payload.request_key
                )
        return result
    except ai_service.AIError as exc:
        return _fail(exc)


@router.post("/purchase")
def purchase_advice(payload: AiPurchaseIn, scope: Scope = Depends(get_scope)):
    item = payload.model_dump(exclude={"request_key"})
    try:
        with connect() as conn:
            result = ai_service.explain_purchase(
                conn, scope.user_id, item=item, request_key=payload.request_key
            )
        return result
    except ai_service.AIError as exc:
        return _fail(exc)


@router.post("/classify")
def classify(payload: AiClassifyIn, scope: Scope = Depends(get_scope)):
    try:
        with connect() as conn:
            result = ai_service.suggest_categories(
                conn, scope.user_id, tx_ids=payload.tx_ids, request_key=payload.request_key
            )
        return result
    except ai_service.AIError as exc:
        return _fail(exc)


@router.post("/review")
def review(payload: AiReviewIn, scope: Scope = Depends(get_scope)):
    """已分类账单的复核（和 /classify 是两个独立入口）。

    只把用户勾选的、已经有分类的记录发出去，模型只回答"哪些可能不对"。
    这里不改账本：用户逐条确认后，才走账单接口改分类。
    """
    try:
        with connect() as conn:
            result = ai_service.review_categories(
                conn, scope.user_id, tx_ids=payload.tx_ids, request_key=payload.request_key
            )
        return result
    except ai_service.AIError as exc:
        return _fail(exc)


@router.get("/log")
def recent_calls(
    limit: int = Query(default=10, ge=1, le=50), scope: Scope = Depends(get_scope)
) -> dict[str, Any]:
    """最近几次调用（只有元信息，没有账单内容、没有回复全文）。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, kind, purpose, status, ok, error_kind, latency_ms, tokens_in, tokens_out,"
            " persona_id, persona_version, called_at FROM ai_call_log WHERE user_id IS ?"
            " ORDER BY id DESC LIMIT ?",
            (scope.user_id, limit),
        ).fetchall()
        return {"ok": True, "items": [dict(row) for row in rows],
                "quota": ai_service.quota_state(conn, scope.user_id)}


@router.get("/fields")
def sent_fields() -> dict[str, Any]:
    """公开说明：每个功能发什么、不发什么（登录页与设置页可以引用）。"""
    return {"ok": True, "sent_fields": SENT_FIELDS, "not_sent": NOT_SENT,
            "consent_version": config.AI_CONSENT_VERSION}

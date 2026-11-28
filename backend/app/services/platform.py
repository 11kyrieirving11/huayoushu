"""平台适配：识别账单来自哪个平台，并把该平台的"状态 / 收支 / 交易类型"翻译成统一口径。

为什么要单独一层：支付宝和微信的列名、状态词、收支写法都不一样，
但它们必须落到**同一套**字段上（见 app/services/txn_contract.py），
后面的去重、预算、统计、第三阶段 AI 建议都只认这一套。

这一层只做确定性翻译，不猜用途、不猜分类：
- 状态词只映射到 success / pending / failed / closed 四态，拿不准就返回 None（交给人工确认）；
- 收支 "不计收支"、微信的 "/" 都按交易性质再判断，判断不出来就返回 None；
- "转账 / 红包" 只标注交易性质，**不**替用户决定"算不算消费"。
"""

from __future__ import annotations

from typing import Any, Iterable

from .import_excel import cell_text  # 轻量复用，避免两套文本清洗

# --------------------------------------------------------------------------- #
# 平台
# --------------------------------------------------------------------------- #

PLATFORM_LABELS: dict[str, str] = {
    "alipay": "支付宝",
    "wechat": "微信",
    "other": "其他平台",
    "unknown": "不确定",
}

# 支付宝导出文件里稳定出现的列
ALIPAY_HEADER_HINTS = ("交易分类", "商品说明", "对方账号", "交易订单号", "商家订单号")
# 微信导出文件里稳定出现的列
WECHAT_HEADER_HINTS = ("交易类型", "交易单号", "商户单号", "当前状态", "支付方式")


def detect_platform(headers: Iterable[str], filename: str = "") -> dict[str, Any]:
    """按表头判断平台。判断不出来就返回 unknown，不硬猜。"""
    names = [cell_text(h) for h in headers if cell_text(h)]
    blob = " ".join(names)
    alipay_hits = [hint for hint in ALIPAY_HEADER_HINTS if hint in blob]
    wechat_hits = [hint for hint in WECHAT_HEADER_HINTS if hint in blob]
    lower_name = (filename or "").lower()

    if len(alipay_hits) >= 2 and len(alipay_hits) > len(wechat_hits):
        return {
            "platform": "alipay",
            "label": PLATFORM_LABELS["alipay"],
            "evidence": "表头里有 " + "、".join(alipay_hits) + "，是支付宝导出的样子",
        }
    if len(wechat_hits) >= 2 and len(wechat_hits) > len(alipay_hits):
        return {
            "platform": "wechat",
            "label": PLATFORM_LABELS["wechat"],
            "evidence": "表头里有 " + "、".join(wechat_hits) + "，是微信支付账单的样子",
        }
    if "支付宝" in lower_name or "alipay" in lower_name:
        return {"platform": "alipay", "label": PLATFORM_LABELS["alipay"], "evidence": "文件名里写着支付宝"}
    if "微信" in lower_name or "wechat" in lower_name:
        return {"platform": "wechat", "label": PLATFORM_LABELS["wechat"], "evidence": "文件名里写着微信"}
    return {
        "platform": "unknown",
        "label": PLATFORM_LABELS["unknown"],
        "evidence": "表头和文件名都看不出是哪个平台，请手动选一个",
    }


# --------------------------------------------------------------------------- #
# 交易性质（nature）：这笔钱为什么动
# --------------------------------------------------------------------------- #

NATURE_LABELS: dict[str, str] = {
    "consumption": "消费",
    "transfer": "转账",
    "redpacket": "红包",
    "refund": "退款",
    "topup": "充值",
    "withdraw": "提现",
    "internal": "账户内部流转",
    "other": "其他",
}

# 只有这些性质算"消费用途"，会进消费分类统计
CONSUMPTION_NATURES = ("consumption", "other")

# 微信"交易类型" → 交易性质
WECHAT_NATURE_MAP: dict[str, str] = {
    "商户消费": "consumption",
    "扫二维码付款": "consumption",
    "二维码收款": "consumption",
    "转账": "transfer",
    "微信红包": "redpacket",
    "微信红包（单发）": "redpacket",
    "微信红包（群红包）": "redpacket",
    "群收款": "transfer",
    "零钱提现": "withdraw",
    "零钱充值": "topup",
    # 带「-退款」的类型要看清退的是什么东西：
    # 红包退回、转账退回都不是消费退款，不能拿去抵扣消费（2C 验收问题二）。
    "中信银行-退款": "refund",
    "中铁网络-退款": "refund",
    "商户消费-退款": "refund",
    "微信红包-退款": "redpacket",
    "微信红包（单发）-退款": "redpacket",
    "微信红包（群红包）-退款": "redpacket",
    "转账-退款": "transfer",
    "群收款-退款": "transfer",
}

# 支付宝"交易分类" → 交易性质
ALIPAY_NATURE_MAP: dict[str, str] = {
    "转账红包": "transfer",
    "账户存取": "internal",
    "退款": "refund",
    "收入": "other",
}

# 支付宝"交易分类" → 消费分类（只是别名映射，不是按关键词猜）
ALIPAY_CATEGORY_ALIAS: dict[str, str] = {
    "餐饮美食": "餐饮",
    "日用百货": "日用",
    "文化休闲": "娱乐社交",
    "家居家装": "日用",
    "母婴亲子": "日用",
    "数码电器": "其他",
    "生活服务": "其他",
    "商业服务": "其他",
    "保险": "其他",
    "充值缴费": "其他",
    "账户存取": "其他",
    "转账红包": "其他",
    "退款": "其他",
    "收入": "其他",
}

# 支付宝"交易分类"里明确属于消费的取值（真实样本里出现过的 + 常见几类）
ALIPAY_CONSUMPTION_CATEGORIES = (
    "餐饮美食", "日用百货", "生活服务", "文化休闲", "数码电器", "商业服务",
    "家居家装", "保险", "母婴亲子", "充值缴费", "交通出行", "爱车养车",
    "医疗健康", "运动户外", "宠物", "教育培训", "酒店旅游", "化妆美容",
    "服饰装扮", "图书文娱", "婚庆摄影", "投资理财",
)

# 出现这些词时**不能**当作分类依据（平台名/订单号/无信息量）
CATEGORY_NOISE = (
    "淘宝",
    "天猫",
    "拼多多",
    "京东",
    "抖音",
    "快手",
    "美团",
    "饿了么",
    "小红书",
    "闲鱼",
    "转转",
    "得物",
    "唯品会",
    "支付宝",
    "微信支付",
    "扫码",
    "付款",
    "消费",
    "订单",
    "交易",
)

REFUND_WORDS = ("退款", "退货", "已全额退款", "退款成功", "退回")

# 退款「退的是什么」——决定这笔退款能不能抵扣消费
REFUND_SCOPE_LABELS = {
    "consumption": "消费退款",
    "transfer": "转账退回",
    "redpacket": "红包退回",
    "internal": "提现/充值退回",
    "unknown": "性质待确认的退款",
}
# 判断退的是什么东西时看这些词（顺序有意义：先看具体对象，再看"退款"这个泛词）
REFUND_SUBJECT_WORDS = (
    ("redpacket", ("红包", "压岁钱")),
    ("transfer", ("转账", "群收款", "亲友转账")),
)

# 交易性质 → 退款归属
_NATURE_TO_REFUND_SCOPE = {
    "refund": "consumption",
    "consumption": "consumption",
    "transfer": "transfer",
    "redpacket": "redpacket",
    "withdraw": "internal",
    "topup": "internal",
    "internal": "internal",
}


def refund_scope_of(nature: Any) -> str:
    """按交易性质判断退款归属；明确是别的性质就归别的，真判断不出才 unknown。

    没填性质（老数据、或导入时没映射「交易类型」那几列）单独算一档：按 2C 之前的
    历史口径当消费退款，避免学生升级之后老账单里的退款突然不再抵扣。
    但依据文案会写明"没有性质、按历史口径"，用户随时可以把性质改成红包/转账纠正。
    """
    text = cell_text(nature)
    if not text:
        return "consumption"
    return _NATURE_TO_REFUND_SCOPE.get(text, "unknown")


def refund_scope_of_row(row: Any) -> tuple[str, str]:
    """给一笔「退款」记录判断归属，并返回人话依据。

    - 性质本身是转账/红包/提现充值的 → 直接按性质；
    - 性质是「退款」（平台只说这是退款）→ 再看商户/商品/备注里有没有红包、转账的字样，
      有就归到对应归属；什么都没有才按消费退款处理，**并把依据写出来**，
      让用户能看见"程序是根据什么这么判的"，而不是悄悄抵扣。
    """
    nature = row.get("nature") if isinstance(row, dict) else None
    nature_text = cell_text(nature)
    scope = refund_scope_of(nature)
    if scope != "consumption":
        return scope, f"交易性质是「{NATURE_LABELS.get(scope, scope)}」"
    texts = " ".join(
        cell_text(row.get(key))
        for key in ("merchant", "product", "note", "external_id")
        if isinstance(row, dict)
    )
    for target, words in REFUND_SUBJECT_WORDS:
        for word in words:
            if word in texts:
                return target, f"说明里出现「{word}」，按{NATURE_LABELS[target]}退回处理"
    if not nature_text:
        return (
            "consumption",
            "这笔退款没有交易性质（老数据，或导入时没映射「交易类型」），按历史口径当作消费退款；"
            "如果退的是红包或转账，把性质改成对应项即可",
        )
    return "consumption", "平台把这一行标成退款，按消费退款处理（如果退的是红包或转账，请把性质改成对应项）"


def parse_nature(value: Any, platform: str) -> tuple[str | None, str]:
    """把"交易类型 / 交易分类"翻译成交易性质。返回 (性质, 依据原文)。"""
    text = cell_text(value)
    if not text:
        return None, ""
    if platform == "wechat":
        if text in WECHAT_NATURE_MAP:
            return WECHAT_NATURE_MAP[text], text
        # 先看退的是什么东西，再看「退款」这个泛词：
        # 「微信红包-退款」「转账-退款」退的不是消费，混进消费退款会把净消费算负。
        if "红包" in text:
            return "redpacket", text
        if "转账" in text or "群收款" in text:
            return "transfer", text
        if "退款" in text:
            return "refund", text
        if "提现" in text:
            return "withdraw", text
        if "充值" in text:
            return "topup", text
        return None, text
    if platform == "alipay":
        if text in ALIPAY_NATURE_MAP:
            return ALIPAY_NATURE_MAP[text], text
        if "红包" in text or "转账" in text:
            return "transfer", text
        if "退款" in text:
            return "refund", text
        if text in ALIPAY_CONSUMPTION_CATEGORIES:
            return "consumption", text
        # 认不出来的取值归 other：统计里仍按消费口径算（other 在消费口径内），
        # 但不假装"已确认是普通消费"，也不据此推分类。
        return "other", text
    return None, text


def platform_category_alias(value: Any, platform: str) -> tuple[str | None, str]:
    """平台的"消费分类"列 → 现有九类。只做别名映射，不做关键词联想。"""
    text = cell_text(value)
    if not text or platform != "alipay":
        return None, ""
    category = ALIPAY_CATEGORY_ALIAS.get(text)
    return category, text


# --------------------------------------------------------------------------- #
# 状态
# --------------------------------------------------------------------------- #

# 明确"钱已经付出去/收到了"的说法
STATUS_SUCCESS_WORDS = (
    "交易成功",
    "支付成功",
    "转账成功",
    "退款成功",
    "已转账",
    "对方已收钱",
    "已存入零钱",
    "充值完成",
    "提现已到账",
    "已收款",
    "已完成",
    "已全额退款",
    "成功",
)
STATUS_PENDING_WORDS = ("等待付款", "待付款", "处理中", "待确认", "等待支付")
STATUS_CLOSED_WORDS = ("交易关闭", "已关闭", "关闭", "已取消", "已撤销")
STATUS_FAILED_WORDS = ("交易失败", "支付失败", "失败")
# 钱已付、货没到的说法：不是"没付"，只是还在流程里
STATUS_PAID_NOT_DELIVERED = ("等待确认收货", "等待发货", "备货中", "待收货")


def resolve_status(raw_status: Any, *, platform: str, nature: str | None) -> tuple[str | None, list[dict[str, Any]], str]:
    """返回 (状态, 提示列表, 说明)。状态只能是 success/pending/failed/closed 或 None。"""
    from .import_excel import _issue  # 局部导入，避免循环依赖

    text = cell_text(raw_status)
    if not text:
        return None, [_issue("status_missing", "error", "status", "这一行没有交易状态，需要你选一个")], ""

    for word in STATUS_CLOSED_WORDS:
        if text == word or (word in text and "未" not in text):
            return "closed", [], f"平台原文「{text}」：交易已经关闭，不计入支出"
    for word in STATUS_FAILED_WORDS:
        if word in text:
            return "failed", [], f"平台原文「{text}」：交易失败，不计入支出"
    for word in STATUS_PAID_NOT_DELIVERED:
        if word in text:
            return (
                "success",
                [
                    _issue(
                        "status_paid_not_delivered",
                        "info",
                        "status",
                        f"平台原文「{text}」：钱已经付了，只是还没收货，按成功处理（不影响预算）",
                    )
                ],
                f"平台原文「{text}」：钱已付、货未到",
            )
    if text == "已全额退款" or text == "退款成功":
        return (
            "success",
            [],
            f"平台原文「{text}」：这笔已经退过款，退款记录请另外核对该账单里的那一行",
        )
    for word in STATUS_PENDING_WORDS:
        if word in text:
            return "pending", [], f"平台原文「{text}」：还没完成，先按待确认处理"
    for word in STATUS_SUCCESS_WORDS:
        if text == word or word in text:
            return "success", [], f"平台原文「{text}」：已完成"

    return (
        None,
        [
            _issue(
                "status_unknown",
                "error",
                "status",
                f"看不懂交易状态「{text}」，可选：成功 / 待确认 / 失败 / 已关闭",
            )
        ],
        "",
    )


# --------------------------------------------------------------------------- #
# 收支方向
# --------------------------------------------------------------------------- #


def resolve_direction(
    raw_direction: Any,
    *,
    platform: str,
    nature: str | None,
    status: str | None,
) -> tuple[str | None, list[dict[str, Any]], str]:
    """返回 (方向, 提示列表, 说明)。方向只能是 expense/income/refund/transfer 或 None。"""
    from .import_excel import _issue

    text = cell_text(raw_direction)

    # 1) 平台内部流转：充值 / 提现 / 账户存取 —— 钱只是在自己账户之间挪，不算消费
    if nature in ("topup", "withdraw", "internal"):
        return (
            "transfer",
            [
                _issue(
                    "direction_internal_flow",
                    "info",
                    "direction",
                    "账户内部流转（充值/提现/存取），不算消费，也不会扣预算",
                )
            ],
            f"交易性质是「{NATURE_LABELS.get(nature, nature)}」，按账户内部流转处理",
        )

    # 2) 退款：不管平台写"收入"还是"不计收支"，都进退款口径
    if nature == "refund":
        return "refund", [], "交易性质是退款，按退款处理（会去抵扣同类支出）"

    if text == "":
        return None, [_issue("direction_missing", "error", "direction", "这一行没有收支方向，需要你选一个")], ""

    # 3) 微信的 "/"：不等于缺失，也不等于收入或支出
    if text == "/":
        return (
            None,
            [
                _issue(
                    "direction_slash",
                    "error",
                    "direction",
                    "这一行的收支写的是「/」。微信在退款、提现、充值这类记录上会这样写，"
                    "程序不替你猜：请按实际情况选 支出 / 收入 / 退款 / 转账",
                )
            ],
            "收支列是「/」，含义不唯一",
        )

    # 4) 支付宝的"不计收支"
    if text == "不计收支":
        if nature in ("transfer", "redpacket"):
            return (
                "transfer",
                [
                    _issue(
                        "direction_not_counted",
                        "warn",
                        "direction",
                        f"平台把这一行标成「不计收支」（{NATURE_LABELS.get(nature, nature)}）。"
                        "默认按转账处理、不扣预算；如果它其实是你的消费，请改成支出",
                    )
                ],
                "平台标注不计收支",
            )
        return (
            None,
            [
                _issue(
                    "direction_not_counted",
                    "error",
                    "direction",
                    "平台把这一行标成「不计收支」，程序看不出它到底算不算你的消费，需要你确认",
                )
            ],
            "平台标注不计收支，但看不出性质",
        )

    lowered = text.lower()
    mapping = {
        "支出": "expense",
        "支": "expense",
        "消费": "expense",
        "付款": "expense",
        "转出": "expense",
        "expense": "expense",
        "收入": "income",
        "收": "income",
        "收款": "income",
        "转入": "income",
        "income": "income",
        "退款": "refund",
        "退货": "refund",
        "refund": "refund",
        "转账": "transfer",
        "transfer": "transfer",
    }
    key = mapping.get(text) or mapping.get(lowered)
    if key is None:
        return (
            None,
            [
                _issue(
                    "direction_unknown",
                    "error",
                    "direction",
                    f"看不懂收支方向「{text}」，可选：支出 / 收入 / 退款 / 转账",
                )
            ],
            "",
        )

    notes: list[dict[str, Any]] = []
    if nature == "transfer" and key == "expense":
        notes.append(
            _issue(
                "nature_transfer_needs_purpose",
                "warn",
                "nature",
                "这是一笔给他人/从他人处的转账：钱确实出去了，会算进可用资金的减少；"
                "但它默认不算「消费」，不计入分类占比。如果这是消费（比如付给店家），"
                "请把交易性质改成「消费」",
            )
        )
    if nature == "redpacket" and key == "expense":
        notes.append(
            _issue(
                "nature_redpacket_needs_purpose",
                "warn",
                "nature",
                "这是一笔红包支出：默认算支出、不算消费；如果是给商家的付款，请改成「消费」",
            )
        )
    return key, notes, f"平台原文「{text}」"

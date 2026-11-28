"""消费分类的确定性规则。

三个阶段的分工，这里必须说清楚（否则以后会有人偷偷接模型）：

1. 平台给了明确分类（例：支付宝「交易分类 = 餐饮美食」）→ 用别名映射，标 `platform`；
2. 平台没给或给的是宽泛分类（例：微信「交易类型 = 商户消费」）→ 用本文件的固定关键词规则，标 `rule`；
3. 规则也没命中 → 标 `unresolved`，放「其他」，并提示用户核对。**不猜、不调用模型**。

第四阶段（截图识别）如果接入多模态模型，模型只能给出"文本里写了什么"，
分类仍然要回到这里做，并且模型给的分类只作为候选，必须带 `source="model"` 让用户看得见。

规则的两个硬要求：
- **可解释**：每条结果都要带原因（命中了哪个词、来自哪个平台分类），UI 上直接显示；
- **不误判**：平台名（淘宝/美团/小红书…）和订单号不算证据。
  例：商户只有「美团」，不能判成餐饮；只有「淘宝」不能判成日用。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .import_excel import cell_text

# 分类来源，UI 上要显示"这条分类是怎么来的"
CATEGORY_SOURCES: dict[str, str] = {
    "user": "你手动选的",
    "user_rule": "你的自定义规则（第三阶段开放）",
    "platform": "平台分类转换",
    "rule": "关键词规则",
    "default": "没认出来，先放「其他」",
    "model": "模型识别（仅截图，待核对）",
}

# 顺序就是优先级：先命中先返回。写在前面的类别更具体。
RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "餐饮",
        (
            "食堂", "餐厅", "饭店", "小吃", "外卖", "奶茶", "咖啡", "星巴克", "瑞幸",
            "蜜雪", "茶百道", "古茗", "烧烤", "火锅", "面馆", "拉面", "米线", "麻辣烫",
            "汉堡", "肯德基", "麦当劳", "必胜客", "早餐", "午饭", "晚饭", "夜宵",
            "零食", "水果", "冰淇淋", "甜品", "烘焙", "面包",
        ),
    ),
    (
        "交通",
        (
            "地铁", "公交", "公共交通", "交通卡", "打车", "滴滴", "出租车", "网约车",
            "高铁", "火车票", "机场", "机票", "单车", "加油", "停车", "高速", "通行费",
            "共享出行", "车费",
        ),
    ),
    (
        "学习",
        (
            "书店", "图书", "教材", "文具", "打印", "复印", "课程", "网课", "考试",
            "报名费", "学费", "培训", "图书馆", "知网", "论文", "实验",
        ),
    ),
    (
        "日用",
        (
            "超市", "便利店", "日用品", "纸巾", "卫生纸", "洗漱", "牙膏", "洗发",
            "洗衣", "宿舍", "家居", "清洁", "百货", "五金", "快递", "理发", "眼镜",
        ),
    ),
    (
        "娱乐社交",
        (
            "电影", "影城", "游戏", "网吧", "ktv", "酒吧", "聚会", "会员", "视频",
            "音乐", "演出", "门票", "桌游", "剧本杀", "密室", "演唱会", "周边",
        ),
    ),
    (
        "医疗",
        (
            "医院", "药房", "药店", "药品", "诊所", "门诊", "挂号", "体检", "牙科",
            "疫苗", "医保",
        ),
    ),
    (
        "住宿水电",
        (
            "房租", "住宿", "酒店", "宾馆", "民宿", "水费", "电费", "燃气", "物业",
            "宿舍水电", "洗浴",
        ),
    ),
    (
        "通讯",
        (
            "话费", "流量", "手机充值", "中国移动", "中国联通", "中国电信", "宽带",
            "校园网", "网费",
        ),
    ),
]

# 这些词只说明"在哪个平台付的钱"，不能当成消费证据
NOISE_WORDS: tuple[str, ...] = (
    "淘宝", "天猫", "拼多多", "京东", "抖音", "快手", "美团", "饿了么", "小红书",
    "闲鱼", "转转", "得物", "唯品会", "支付宝", "微信支付", "微信支付分", "支付宝中国",
    "扫码", "二维码", "付款", "支付", "消费", "订单", "交易", "商户单号", "交易单号",
)

# 订单号/流水号这类纯数字串同样没有分类信息
_NUMBER_LIKE = re.compile(r"[A-Za-z0-9\-_]{6,}")


def clean_text(text: str) -> str:
    """去掉平台名、订单号和多余空白，只留下可能有分类信息的词。"""
    value = cell_text(text)
    if not value:
        return ""
    value = _NUMBER_LIKE.sub(" ", value)
    for word in NOISE_WORDS:
        value = value.replace(word, " ")
    return re.sub(r"\s+", " ", value).strip()


def matched_keyword(texts: Iterable[str]) -> tuple[str, str] | None:
    """返回 (分类, 命中的词)。只返回第一条命中，保证结果可复现。"""
    cleaned = [clean_text(t) for t in texts]
    blob = " ".join(part for part in cleaned if part).lower()
    if not blob:
        return None
    for category, keywords in RULES:
        for keyword in keywords:
            if keyword in blob:
                return category, keyword
    return None


def suggest_category(
    texts: Iterable[str],
    *,
    platform_category: Any = None,
    platform_alias: str | None = None,
) -> dict[str, Any]:
    """给出一个分类建议，永远返回结果（最差也是「其他」），但一定带来源和原因。

    - platform_alias: 平台分类经别名映射后的结果（支付宝「餐饮美食」→ 餐饮）
    - platform_category: 平台分类原文，只用于写原因
    """
    if platform_alias and platform_alias != "其他":
        return {
            "category": platform_alias,
            "source": "platform",
            "reason": f"平台分类「{cell_text(platform_category) or '未命名'}」→ {platform_alias}",
            "confidence": "high",
        }

    hit = matched_keyword(texts)
    if hit is not None:
        category, keyword = hit
        return {
            "category": category,
            "source": "rule",
            "reason": f"商户或商品里出现「{keyword}」，按规则归到 {category}",
            "confidence": "medium",
        }

    return {
        "category": "其他",
        "source": "default",
        "reason": "商户和商品里没有能识别的关键词，先放在「其他」，请核对",
        "confidence": "low",
    }

"""消费分类：固定枚举。

阶段 1 不支持用户新建分类（避免阶段 2 的商家→分类映射与图表图例失控），
但允许用户修改任意一笔记录的分类——这是需求里明确要求的能力。
"""

from __future__ import annotations

CATEGORIES: list[str] = [
    "餐饮",
    "交通",
    "学习",
    "日用",
    "娱乐社交",
    "医疗",
    "住宿水电",
    "通讯",
    "其他",
]

DEFAULT_CATEGORY = "其他"

# 类别说明：只解释用途，不对用户做任何评价
CATEGORY_HINTS: dict[str, str] = {
    "餐饮": "食堂、外卖、零食",
    "交通": "公交地铁、打车、火车",
    "学习": "书、文具、课程、打印",
    "日用": "洗护、纸巾、宿舍用品",
    "娱乐社交": "电影、聚会、游戏、会员",
    "医疗": "药品、挂号、体检",
    "住宿水电": "房租、宿舍费、水电",
    "通讯": "话费、流量",
    "其他": "暂时无法归类",
}

URGENCY_OPTIONS: list[dict[str, str]] = [
    {"key": "high", "label": "近期必须用"},
    {"key": "medium", "label": "早晚要买，但不急"},
    {"key": "low", "label": "只是想看看"},
]


def normalize_category(value: str | None) -> str:
    text = (value or "").strip()
    return text if text in CATEGORIES else DEFAULT_CATEGORY


def is_category(value: str | None) -> bool:
    return (value or "").strip() in CATEGORIES

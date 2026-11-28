"""金额工具：整数分存取、字符串解析、按权重分摊。

所有金额在数据库和 API 中都是"分"的整数。
前端输入"元"，用字符串切分转成分，绝不使用浮点数乘法（12.55 * 100 = 1254.9999...）。
"""

from __future__ import annotations

import re

# 单笔上限 9,999,999.99 元
MAX_CENTS = 999_999_999

_AMOUNT_RE = re.compile(r"^\d{1,7}(\.\d{1,2})?$")


class MoneyError(ValueError):
    """金额格式或范围不合法，消息可直接展示给用户。"""


def parse_yuan_to_cents(raw: str | int) -> int:
    """把用户输入的"元"字符串转成整数分。

    允许 "12"、"12.5"、"12.55"、"1,234.50"；拒绝负数、0、三位小数、科学计数法。
    """
    if isinstance(raw, bool):  # bool 是 int 的子类，必须先挡住
        raise MoneyError("金额必须是数字")
    if isinstance(raw, int):
        text = str(raw)
    else:
        text = str(raw or "").strip().replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
        text = text.strip().lstrip("+")

    if not text:
        raise MoneyError("金额不能为空")
    if text.startswith("-"):
        raise MoneyError("金额不能为负数；收入或退款请用「类型」区分")
    if not _AMOUNT_RE.match(text):
        raise MoneyError("金额格式不正确，最多两位小数，例如 12.50")

    integer_part, _, fraction_part = text.partition(".")
    fraction_part = (fraction_part + "00")[:2]
    cents = int(integer_part) * 100 + int(fraction_part)

    if cents <= 0:
        raise MoneyError("金额必须大于 0")
    if cents > MAX_CENTS:
        raise MoneyError("单笔金额不能超过 9,999,999.99 元")
    return cents


def format_cents(cents: int) -> str:
    """分 -> "1234.50"，仅用于展示与日志。"""
    negative = cents < 0
    value = abs(int(cents))
    text = f"{value // 100}.{value % 100:02d}"
    return f"-{text}" if negative else text


def allocate_cents(total_cents: int, weights: list[int]) -> list[int]:
    """按权重把一笔钱分摊成整数分，合计严格等于 total_cents（最大余数法）。

    用于 AI 提出的分类分配建议等场景：不允许出现"各项加起来差 1 分"。
    """
    if not weights:
        return []
    total_weight = sum(weights)
    if total_weight <= 0:
        raise MoneyError("分摊权重之和必须大于 0")

    sign = -1 if total_cents < 0 else 1
    amount = abs(int(total_cents))

    base = [amount * w // total_weight for w in weights]
    remainders = sorted(
        range(len(weights)),
        key=lambda i: (amount * weights[i]) % total_weight,
        reverse=True,
    )
    leftover = amount - sum(base)
    for index in remainders[:leftover]:
        base[index] += 1
    return [sign * value for value in base]

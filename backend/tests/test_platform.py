"""阶段 2C：平台识别 + 交易性质 + 方向/状态解析（真实账单里那些稀奇古怪的写法）。"""

from __future__ import annotations

import pytest

from app.services import platform as platform_mod


ALIPAY_HEADERS = [
    "交易时间", "交易分类", "交易对方", "对方账号", "商品说明",
    "收/支", "金额", "收/付款方式", "交易状态", "交易订单号",
]
WECHAT_HEADERS = [
    "交易时间", "交易类型", "交易对方", "商品", "收/支",
    "金额(元)", "支付方式", "当前状态", "交易单号",
]


def _codes(issues):
    return [item["code"] for item in issues]


# ---------------------------------------------------------------- 平台识别


def test_detect_alipay_by_header_names():
    result = platform_mod.detect_platform(ALIPAY_HEADERS, "账单.xlsx")
    assert result["platform"] == "alipay"
    assert result["label"] == "支付宝"
    assert "交易分类" in result["evidence"]


def test_detect_wechat_by_header_names():
    result = platform_mod.detect_platform(WECHAT_HEADERS, "微信支付账单流水文件.xlsx")
    assert result["platform"] == "wechat"
    assert "交易单号" in result["evidence"]


def test_detect_wechat_by_filename_when_headers_are_generic():
    result = platform_mod.detect_platform(["交易时间", "金额"], "微信支付账单流水文件(2026).xlsx")
    assert result["platform"] == "wechat"
    assert "文件名" in result["evidence"]


def test_detect_unknown_when_nothing_matches():
    result = platform_mod.detect_platform(["日期", "金额", "说明"], "我的账.xlsx")
    assert result["platform"] == "unknown"
    # 认不出来就明说，不能默认当成支付宝
    assert "看不出" in result["evidence"]


# ---------------------------------------------------------------- 交易性质


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("商户消费", "consumption"),
        ("扫二维码付款", "consumption"),
        ("转账", "transfer"),
        ("微信红包", "redpacket"),
        ("零钱提现", "withdraw"),
        ("零钱充值", "topup"),
        ("中铁网络-退款", "refund"),
    ],
)
def test_wechat_nature_mapping(raw, expected):
    nature, _reason = platform_mod.parse_nature(raw, "wechat")
    assert nature == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("餐饮美食", "consumption"),
        ("日用百货", "consumption"),
        ("转账红包", "transfer"),
        ("退款", "refund"),
        ("账户存取", "internal"),
    ],
)
def test_alipay_nature_mapping(raw, expected):
    nature, _reason = platform_mod.parse_nature(raw, "alipay")
    assert nature == expected


def test_unknown_nature_falls_back_to_other_not_consumption():
    nature, reason = platform_mod.parse_nature("神秘类型", "alipay")
    # 支付宝的分类列里出现没见过的词：归 other，而不是假装"已确认是消费"
    assert nature == "other"
    assert reason == "神秘类型"


# ---------------------------------------------------------------- 方向


def test_wechat_slash_with_internal_flow_becomes_transfer():
    direction, issues, _note = platform_mod.resolve_direction(
        "/", platform="wechat", nature="topup", status=None
    )
    assert direction == "transfer"
    assert "direction_internal_flow" in _codes(issues)


def test_wechat_slash_with_unknown_nature_is_error():
    direction, issues, _note = platform_mod.resolve_direction(
        "/", platform="wechat", nature=None, status=None
    )
    assert direction is None
    assert "direction_slash" in _codes(issues)


def test_alipay_not_counted_direction_is_not_silently_success():
    direction, issues, _note = platform_mod.resolve_direction(
        "不计收支", platform="alipay", nature=None, status=None
    )
    assert direction is None
    assert "direction_not_counted" in _codes(issues)


def test_alipay_not_counted_transfer_is_warned_not_dropped():
    direction, issues, _note = platform_mod.resolve_direction(
        "不计收支", platform="alipay", nature="transfer", status=None
    )
    assert direction == "transfer"
    codes = _codes(issues)
    assert "direction_not_counted" in codes
    assert issues[0]["level"] == "warn"


def test_redpacket_outgoing_becomes_expense_with_warning():
    direction, issues, _note = platform_mod.resolve_direction(
        "支出", platform="wechat", nature="redpacket", status=None
    )
    assert direction == "expense"
    assert "nature_redpacket_needs_purpose" in _codes(issues)


# ---------------------------------------------------------------- 状态


def test_wait_delivery_is_success_with_info():
    status, issues, _note = platform_mod.resolve_status(
        "等待确认收货", platform="alipay", nature="consumption"
    )
    assert status == "success"
    assert _codes(issues) == ["status_paid_not_delivered"]
    assert issues[0]["level"] == "info"


def test_full_refund_status_is_success():
    status, issues, note = platform_mod.resolve_status(
        "已全额退款", platform="wechat", nature="consumption"
    )
    assert status == "success"
    # 退款标记由 import_excel 那一层补（status_refunded_marker），这里只负责状态本身
    assert issues == []
    assert "退款" in note


def test_unknown_status_is_none():
    status, issues, _note = platform_mod.resolve_status(
        "玄学状态", platform="wechat", nature=None
    )
    assert status is None
    assert "status_unknown" in _codes(issues)

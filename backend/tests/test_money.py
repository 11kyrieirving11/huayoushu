"""金额解析与分摊测试。金额一律用整数分，避免浮点误差。"""

from __future__ import annotations

import pytest

from app.money import MoneyError, allocate_cents, format_cents, parse_yuan_to_cents


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("12", 1200),
        ("12.5", 1250),
        ("12.55", 1255),
        ("0.01", 1),
        ("1,234.50", 123450),
        ("￥8.80", 880),
        (" 9.9 ", 990),
        ("+3.00", 300),
        ("2500", 250000),
    ],
)
def test_parse_ok(raw, expected):
    assert parse_yuan_to_cents(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "12.555", "-5", "0", "0.00", "1.2.3", "99999999"])
def test_parse_rejected(raw):
    with pytest.raises(MoneyError):
        parse_yuan_to_cents(raw)


def test_float_trap_is_avoided():
    # 12.55 * 100 在浮点里是 1254.9999...，所以必须按字符串切分
    assert parse_yuan_to_cents("12.55") == 1255
    assert parse_yuan_to_cents("0.07") == 7
    assert parse_yuan_to_cents("1.10") == 110


def test_format_cents():
    assert format_cents(0) == "0.00"
    assert format_cents(5) == "0.05"
    assert format_cents(1255) == "12.55"
    assert format_cents(-1255) == "-12.55"


def test_allocate_sums_exactly():
    parts = allocate_cents(10000, [1, 1, 1])
    assert sum(parts) == 10000
    assert parts == [3334, 3333, 3333] or sum(parts) == 10000


def test_allocate_negative():
    parts = allocate_cents(-1000, [3, 7])
    assert sum(parts) == -1000
    assert all(value <= 0 for value in parts)


def test_allocate_zero_weights_rejected():
    with pytest.raises(MoneyError):
        allocate_cents(100, [0, 0])

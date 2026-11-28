"""截图缺年份时保留月日（阶段 4 补充需求）。

用户要求：截图里只写了「10-20」这种月日、没写年份时，
不要把整行日期丢掉，而是保留月日、让用户自己选年份补齐。

这里只测纯函数 normalize_row，不发网络请求、不碰数据库。
"""

from __future__ import annotations

from app.services.image_ocr import _extract_month_day, normalize_row


def _row(**overrides):
    raw = {
        "trade_date": "10-20",
        "amount_cents": 1500,
        "direction": "expense",
        "status": "success",
        "merchant": "食堂",
        "external_id": "2026102022001445",
    }
    raw.update(overrides)
    return normalize_row(raw, row_no=1, platform="alipay")


def test_extract_month_day_from_common_shapes():
    assert _extract_month_day("10-20") == "10-20"
    assert _extract_month_day("10/20") == "10-20"
    assert _extract_month_day("10月20日") == "10-20"
    assert _extract_month_day("10月20日 12:31") == "10-20"
    assert _extract_month_day("") == ""
    assert _extract_month_day("看不清") == ""


def test_extract_month_day_rejects_impossible_values():
    assert _extract_month_day("13-40") == ""
    assert _extract_month_day("00-00") == ""


def test_month_day_is_kept_and_year_left_to_user():
    row = _row()

    assert row["values"]["date_partial"] == "10-20"
    # 关键：不猜年份，trade_date 仍然留空
    assert row["values"]["trade_date"] == ""

    codes = [item["code"] for item in row["issues"]]
    assert "date_year_missing" in codes
    # 需要用户补年份 → 不能直接当可导入行
    assert row["action"] == "needs_fix"

    message = next(item["message"] for item in row["issues"] if item["code"] == "date_year_missing")
    assert "年份" in message
    assert "10月20" in message


def test_full_date_still_parses_normally():
    row = _row(trade_date="2026-10-20")

    assert row["values"]["trade_date"] == "2026-10-20"
    assert row["values"]["date_partial"] == ""
    assert row["action"] == "import"


def test_no_date_at_all_still_reports_date_missing():
    row = _row(trade_date="看不清", trade_time="")

    assert row["values"]["date_partial"] == ""
    codes = [item["code"] for item in row["issues"]]
    assert "date_missing" in codes
    assert "date_year_missing" not in codes


def test_time_only_text_does_not_break_date_handling():
    row = _row(trade_date="", trade_time="12:31")

    assert row["values"]["trade_date"] == ""
    codes = [item["code"] for item in row["issues"]]
    assert "date_missing" in codes

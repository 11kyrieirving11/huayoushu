"""用真实脱敏账单做回归（阶段 2C）。

这两个文件是队友导出的**真实**账单，只读、不进仓库、不复制进 samples。
文件不在时自动跳过，保证别人 clone 下来也能跑测试。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app import config
from app.services import import_excel

DOCS = Path(config.PROJECT_ROOT) / "docs"
ALIPAY = DOCS / "支付宝交易明细(20260925-20261025)副本.xlsx"
WECHAT = DOCS / "微信支付账单流水文件(20260925-20261025)_20261025202519.xlsx"

ALIPAY_MAPPING = {
    "trade_date": 0,
    "amount": 6,
    "direction": 5,
    "status": 8,
    "merchant": 2,
    "product": 4,
    "note": 11,
    "platform_category": 1,
    "external_id": 9,
}
WECHAT_MAPPING = {
    "trade_date": 0,
    "amount": 5,
    "direction": 4,
    "status": 7,
    "merchant": 2,
    "product": 3,
    "note": 10,
    "nature": 1,
    "external_id": 8,
}


def _needs(path: Path) -> None:
    if not path.exists():
        pytest.skip(f"真实账单样本不在：{path.name}（只读引用，不进仓库）")


def _preview(path: Path, mapping: dict[str, int]) -> dict:
    data = path.read_bytes()
    info = import_excel.inspect_workbook(data, path.name)
    sheet = info["sheets"][0]
    return import_excel.build_preview(
        data,
        sheet_name=sheet["name"],
        header_row=sheet["header_row"] or 1,
        mapping=mapping,
        defaults=None,
        filename=path.name,
    )


def _natures(preview: dict) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in preview["rows"]:
        nature = row["values"].get("nature") or "none"
        counts[nature] = counts.get(nature, 0) + 1
    return counts


def test_alipay_real_file_is_fully_readable():
    _needs(ALIPAY)
    data = ALIPAY.read_bytes()
    info = import_excel.inspect_workbook(data, ALIPAY.name)
    sheet = info["sheets"][0]
    # 真实支付宝导出：前 23 行是说明，表头在第 24 行
    assert sheet["header_row"] == 24
    assert sheet["max_column"] == 12

    preview = _preview(ALIPAY, ALIPAY_MAPPING)
    assert preview["platform"]["platform"] == "alipay"
    # 110 笔全部可导入：没有一行需要人工补字段
    assert preview["counts"]["parsed"] == 110
    assert preview["counts"]["importable"] == 110
    assert preview["counts"]["needs_fix"] == 0
    assert _natures(preview) == {
        "consumption": 94,
        "refund": 6,
        "transfer": 7,
        "internal": 2,
        "other": 1,
    }


def test_wechat_real_file_is_fully_readable():
    _needs(WECHAT)
    data = WECHAT.read_bytes()
    info = import_excel.inspect_workbook(data, WECHAT.name)
    sheet = info["sheets"][0]
    # 真实微信导出：表头在第 18 行
    assert sheet["header_row"] == 18
    assert sheet["max_column"] == 11

    preview = _preview(WECHAT, WECHAT_MAPPING)
    assert preview["platform"]["platform"] == "wechat"
    assert preview["counts"]["parsed"] == 142
    assert preview["counts"]["importable"] == 142
    assert preview["counts"]["needs_fix"] == 0
    assert _natures(preview) == {
        "consumption": 95,
        "transfer": 23,
        # 红包 15 笔 + 「微信红包-退款」1 笔：退款归到"退的是什么"，
        # 所以性质仍然是红包，不再一律算成 refund（2C 验收问题二）
        "redpacket": 16,
        "withdraw": 4,
        "topup": 3,
        # 只剩「中铁网络-退款」这一笔是真正的消费退款
        "refund": 1,
    }
    # 那笔红包退款：方向记成退款，但性质保留红包，并在预览里明确提示"不抵扣消费"
    red_refund = [
        row
        for row in preview["rows"]
        if row["values"]["direction"] == "refund" and row["values"]["nature"] == "redpacket"
    ]
    assert len(red_refund) == 1
    codes = {issue["code"] for issue in red_refund[0]["issues"]}
    assert "refund_non_consumption" in codes


def test_wechat_slash_rows_are_not_counted_as_consumption():
    _needs(WECHAT)
    preview = _preview(WECHAT, WECHAT_MAPPING)
    slash_rows = [row for row in preview["rows"] if row["values"].get("direction") == "transfer"]
    # 7 行"/"（4 提现 + 3 充值）都被判成内部流转
    assert len(slash_rows) >= 7
    for row in slash_rows:
        assert row["values"]["nature"] in ("topup", "withdraw", "internal", "transfer")


def test_wechat_platform_rows_are_not_guessed_into_categories():
    _needs(WECHAT)
    preview = _preview(WECHAT, WECHAT_MAPPING)
    platform_named = [
        row for row in preview["rows"]
        if "美团" in (row["values"].get("merchant") or "")
        or "拼多多" in (row["values"].get("merchant") or "")
    ]
    for row in platform_named:
        # 只有平台名的时候不许猜成餐饮
        if not row["values"].get("product"):
            assert row["values"]["category"] == "其他"
            assert row["values"]["category_source"] == "default"


def test_alipay_refunds_are_refund_not_income():
    _needs(ALIPAY)
    preview = _preview(ALIPAY, ALIPAY_MAPPING)
    refunds = [row for row in preview["rows"] if row["values"].get("nature") == "refund"]
    assert len(refunds) == 6
    for row in refunds:
        assert row["values"]["direction"] == "refund"
        assert row["values"]["status"] == "success"

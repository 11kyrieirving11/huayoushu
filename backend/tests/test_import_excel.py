"""Excel 解析与预览的单元测试（阶段 2A）。

这些测试只碰纯函数，不启动服务、不碰数据库：
喂 bytes 进去，看出来的行对不对、问题原因写没写清楚。
"""

from __future__ import annotations

import io
from datetime import datetime

import pytest
from openpyxl import Workbook

from app import config
from app.services import import_excel
from app.services.import_excel import ImportFileError

HEADER = ["交易时间", "金额", "收支方向", "交易状态", "商户", "分类", "备注", "原始交易号"]
MAPPING = {
    "trade_date": 0,
    "amount": 1,
    "direction": 2,
    "status": 3,
    "merchant": 4,
    "category": 5,
    "note": 6,
    "external_id": 7,
}


def make_xlsx(rows: list[list], headers: list[str] | None = HEADER, sheet: str = "账单", extra: dict | None = None) -> bytes:
    """把若干行写成 xlsx 字节，方便直接喂给解析函数。"""
    workbook = Workbook()
    sheet_obj = workbook.active
    sheet_obj.title = sheet
    if headers is not None:
        sheet_obj.append(headers)
    for row in rows:
        sheet_obj.append(row)
    if extra:
        for title, rows2 in extra.items():
            extra_sheet = workbook.create_sheet(title)
            for row in rows2:
                extra_sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def good_row(**overrides):
    row = [datetime(2025, 9, 1, 12, 0), 15.5, "支出", "成功", "三食堂", "餐饮", "午饭", "T-1"]
    index = {name: position for position, name in enumerate(HEADER)}
    for key, value in overrides.items():
        row[index[key]] = value
    return row


def preview(rows: list[list], **kwargs):
    data = make_xlsx(rows, **{k: v for k, v in kwargs.items() if k in ("headers", "sheet", "extra")})
    mapping = kwargs.get("mapping", MAPPING)
    defaults = kwargs.get("defaults")
    header_row = kwargs.get("header_row", 1)
    return import_excel.build_preview(
        data,
        sheet_name=kwargs.get("select_sheet", "账单"),
        header_row=header_row,
        mapping=mapping,
        defaults=defaults,
    )


# --------------------------------------------------------------------------- #
# 文件级校验
# --------------------------------------------------------------------------- #


def test_inspect_normal_file():
    data = make_xlsx([good_row()])
    info = import_excel.inspect_workbook(data, "账单.xlsx")

    assert info["filename"] == "账单.xlsx"
    assert info["sha256"] == import_excel.file_sha256(data)
    assert len(info["sheets"]) == 1
    sheet = info["sheets"][0]
    assert sheet["name"] == "账单"
    assert sheet["header_row"] == 1
    names = [column["name"] for column in sheet["columns"]]
    assert names[:4] == ["交易时间", "金额", "收支方向", "交易状态"]
    assert sheet["sample_rows"][0]["row_no"] == 2
    assert "15.5" in sheet["sample_rows"][0]["cells"]
    assert info["limits"]["max_rows"] == import_excel.MAX_ROWS


def test_inspect_guesses_header_below_note_rows():
    data = make_xlsx(
        [
            ["以下是模拟数据，用来测试导入", "", "", ""],
            ["表头在第 3 行", "", "", ""],
            ["交易时间", "金额", "收支方向", "商户"],
            [datetime(2025, 9, 1), 12.0, "支出", "食堂"],
        ],
        headers=None,
    )
    info = import_excel.inspect_workbook(data, "账单.xlsx")
    assert info["sheets"][0]["header_row"] == 3
    assert info["sheets"][0]["header_guess_score"] >= 3


def test_inspect_lists_every_sheet():
    data = make_xlsx([good_row()], extra={"第二张": [["交易时间", "金额"], [datetime(2025, 9, 2), 1.0]]})
    info = import_excel.inspect_workbook(data, "账单.xlsx")
    assert [sheet["name"] for sheet in info["sheets"]] == ["账单", "第二张"]


def test_rejects_non_xlsx_suffix():
    with pytest.raises(ImportFileError) as excinfo:
        import_excel.inspect_workbook(b"whatever", "账单.csv")
    assert "只支持 .xlsx" in str(excinfo.value)


def test_rejects_broken_bytes():
    with pytest.raises(ImportFileError) as excinfo:
        import_excel.inspect_workbook(b"not an excel at all", "账单.xlsx")
    assert "不是有效的 .xlsx" in str(excinfo.value)


def test_rejects_zip_that_is_not_excel():
    buffer = io.BytesIO()
    import zipfile

    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("hello.txt", "not excel")
    with pytest.raises(ImportFileError) as excinfo:
        import_excel.inspect_workbook(buffer.getvalue(), "账单.xlsx")
    assert "缺少 Excel 必需的内容" in str(excinfo.value)


def test_rejects_oversized_file(monkeypatch):
    monkeypatch.setattr(config, "MAX_XLSX_BYTES", 50)
    data = make_xlsx([good_row()])
    with pytest.raises(ImportFileError) as excinfo:
        import_excel.inspect_workbook(data, "账单.xlsx")
    assert "超过上限" in str(excinfo.value)


def test_rejects_too_many_rows(monkeypatch):
    monkeypatch.setattr(import_excel, "MAX_ROWS", 3)
    rows = [good_row() for _ in range(5)]
    with pytest.raises(ImportFileError) as excinfo:
        preview(rows)
    assert "超过单次上限" in str(excinfo.value)


def test_rejects_unknown_sheet():
    data = make_xlsx([good_row()])
    with pytest.raises(ImportFileError) as excinfo:
        import_excel.build_preview(data, sheet_name="不存在", header_row=1, mapping=MAPPING)
    assert "没有名为" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# 行级标准化
# --------------------------------------------------------------------------- #


def test_normal_row_is_importable():
    result = preview([good_row()])
    assert result["counts"]["importable"] == 1
    row = result["rows"][0]
    assert row["action"] == "import"
    assert row["row_no"] == 2
    assert row["values"]["trade_date"] == "2025-09-01"
    assert row["values"]["trade_time"] == "12:00:00"
    assert row["values"]["amount_cents"] == 1550
    assert row["values"]["direction"] == "expense"
    assert row["values"]["status"] == "success"
    assert row["values"]["category"] == "餐饮"
    assert row["values"]["external_id"] == "T-1"


def test_amount_formats_are_parsed_to_cents():
    result = preview(
        [
            good_row(金额="1,234.50"),
            good_row(金额="￥8.80"),
            good_row(金额="12.3"),
            good_row(金额=45),
        ]
    )
    assert [row["values"]["amount_cents"] for row in result["rows"]] == [123450, 880, 1230, 4500]


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("12.555", "amount_decimals"),
        ("-5", "amount_negative"),
        ("0", "amount_zero"),
        ("abc", "amount_invalid"),
        ("", "amount_missing"),
    ],
)
def test_bad_amounts_are_flagged_not_guessed(raw, code):
    result = preview([good_row(金额=raw)])
    row = result["rows"][0]
    assert row["action"] == "needs_fix"
    assert row["values"]["amount_cents"] is None
    assert code in [issue["code"] for issue in row["issues"]]


def test_ambiguous_date_is_not_guessed():
    result = preview([good_row(交易时间="03/04/2025")])
    row = result["rows"][0]
    assert row["action"] == "needs_fix"
    codes = [issue["code"] for issue in row["issues"]]
    assert "date_ambiguous" in codes
    assert row["values"]["trade_date"] is None


def test_invalid_date_is_flagged():
    result = preview([good_row(交易时间="2025-13-45")])
    row = result["rows"][0]
    assert row["values"]["trade_date"] is None
    assert "date_invalid" in [issue["code"] for issue in row["issues"]]


def test_supported_date_formats():
    rows = [
        good_row(交易时间="2025-09-05"),
        good_row(交易时间="2025/9/6"),
        good_row(交易时间="2025.09.07"),
        good_row(交易时间="2025年9月8日 13:45:00"),
        good_row(交易时间="20250909"),
    ]
    result = preview(rows)
    assert [row["values"]["trade_date"] for row in result["rows"]] == [
        "2025-09-05",
        "2025-09-06",
        "2025-09-07",
        "2025-09-08",
        "2025-09-09",
    ]


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        # 阶段 2C 起：「不计收支」不再只说"方向没确认"，而是明确告诉用户
        # "这是一笔资金流转，不是消费"，所以错误码从 direction_ambiguous 变成更具体的
        # direction_not_counted。两者都表示这一行必须人工处理，语义更清楚了。
        ("不计收支", "direction_not_counted"),
        ("玄学", "direction_unknown"),
        ("", "direction_missing"),
    ],
)
def test_unknown_direction_is_pending(raw, code):
    result = preview([good_row(收支方向=raw)])
    row = result["rows"][0]
    assert row["action"] == "needs_fix"
    assert row["values"]["direction"] is None
    assert code in [issue["code"] for issue in row["issues"]]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("交易成功", "success"),
        ("退款成功", "success"),
        ("交易关闭", "closed"),
        ("已关闭", "closed"),
        ("交易失败", "failed"),
        ("等待付款", "pending"),
    ],
)
def test_status_mapping(raw, expected):
    result = preview([good_row(交易状态=raw)])
    assert result["rows"][0]["values"]["status"] == expected


def test_unknown_status_is_pending():
    result = preview([good_row(交易状态="支付宝说了算")])
    row = result["rows"][0]
    assert row["action"] == "needs_fix"
    assert "status_unknown" in [issue["code"] for issue in row["issues"]]


def test_summary_row_is_skipped_with_reason():
    result = preview([good_row(), ["合计", 2345.7, "", "", "", "", "这一行是汇总", ""]])
    skipped = [row for row in result["rows"] if row["action"] == "skip"]
    assert len(skipped) == 1
    assert "汇总" in skipped[0]["issues"][0]["message"]
    assert result["counts"]["skipped"] == 1
    assert result["counts"]["importable"] == 1


def test_blank_row_is_ignored():
    result = preview([good_row(), ["", "", "", "", "", "", "", ""]])
    assert result["counts"]["parsed"] == 1


def test_unknown_category_is_hinted_not_dropped():
    result = preview([good_row(分类="餐饮美食")])
    row = result["rows"][0]
    assert row["values"]["category"] == "餐饮"
    assert row["action"] == "import"
    # 能被关键词认出来的分类：直接采用，只留一条提示（info，不挡导入）
    assert "category_guessed" in [issue["code"] for issue in row["issues"]]
    assert row["issues"][0]["level"] == "info"


def test_really_unknown_category_keeps_warning():
    result = preview([good_row(分类="量子纠缠")])
    row = result["rows"][0]
    issues = {issue["code"]: issue for issue in row["issues"]}
    # 认不出来的分类：不进值，留一条 warn 让人来选（最终值可能由商户兜底猜出来）
    assert "category_unknown" in issues
    assert issues["category_unknown"]["level"] == "warn"
    assert row["values"]["category"] != "量子纠缠"


def test_category_guessed_from_merchant_when_column_missing():
    result = preview([good_row(分类="")], mapping={**MAPPING, "category": None})
    row = result["rows"][0]
    assert row["values"]["category"] == "餐饮"


def test_formula_cell_is_flagged():
    data = make_xlsx([["2025-09-01", None, "支出", "成功", "食堂", "餐饮", "", "T-1"]])
    # 用公式覆盖金额单元格（openpyxl 写入公式字符串，不会计算）
    workbook = __import__("openpyxl").load_workbook(io.BytesIO(data))
    workbook["账单"]["B2"] = "=SUM(1,2)"
    buffer = io.BytesIO()
    workbook.save(buffer)

    result = import_excel.build_preview(buffer.getvalue(), sheet_name="账单", header_row=1, mapping=MAPPING)
    row = result["rows"][0]
    assert row["action"] == "needs_fix"
    assert "formula_cell" in [issue["code"] for issue in row["issues"]]
    assert row["values"]["amount_cents"] is None


def test_missing_required_mapping_is_reported():
    result = preview([good_row()], mapping={**MAPPING, "amount": None})
    assert "金额" in result["missing_required"]
    assert result["counts"]["importable"] == 0


def test_defaults_apply_and_are_counted():
    result = preview(
        [good_row(收支方向=""), good_row(收支方向="")],
        defaults={"direction": "expense", "status": "", "category": ""},
    )
    assert result["counts"]["defaulted"]["direction"] == 2
    assert all(row["action"] == "import" for row in result["rows"])
    assert all(row["values"]["direction"] == "expense" for row in result["rows"])
    assert all("direction" in row["use_defaults"] for row in result["rows"])


def test_missing_column_without_default_stays_pending():
    result = preview([good_row()], mapping={**MAPPING, "status": None})
    row = result["rows"][0]
    assert row["action"] == "needs_fix"
    assert "status_missing" in [issue["code"] for issue in row["issues"]]


def test_row_numbers_match_excel():
    result = preview([good_row(), good_row(), good_row()])
    assert [row["row_no"] for row in result["rows"]] == [2, 3, 4]


# --------------------------------------------------------------------------- #
# 复核意见第 4、5、6 条：表头手改、宽表截断、NaN 金额
# --------------------------------------------------------------------------- #


def make_wide_xlsx(total_columns: int, *, keep: tuple[int, ...] = ()) -> bytes:
    """造一张宽表：只有 keep 里的列有交易数据，其它列是占位文字。"""
    header = [f"占位列{index + 1}" for index in range(total_columns)]
    names = {0: "交易时间", 1: "金额", 2: "收支方向", 3: "交易状态", 4: "商户"}
    for index, name in names.items():
        if index < total_columns:
            header[index] = name
    row: list = ["" for _ in range(total_columns)]
    row[0] = "说明文字，不是交易"
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "账单"
    worksheet.append(header)
    if keep:
        header2 = [f"占位列{index + 1}" for index in range(total_columns)]
        for index, name in {
            0: "说明行",
            keep[0]: "交易时间",
            keep[1]: "金额",
            keep[2]: "收支方向",
            keep[3]: "交易状态",
            keep[4]: "商户",
        }.items():
            header2[index] = name
        workbook.remove(worksheet)
        worksheet = workbook.create_sheet("账单")
        worksheet.append(row)
        worksheet.append(header2)
        row2: list = ["" for _ in range(total_columns)]
        row2[keep[0]] = datetime(2025, 9, 1, 9, 30)
        row2[keep[1]] = 15.5
        row2[keep[2]] = "支出"
        row2[keep[3]] = "成功"
        row2[keep[4]] = "三食堂"
        worksheet.append(row2)
    else:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_wide_sheet_is_rejected_instead_of_silently_truncated():
    """61 列的工作表要明说"太宽"，不能读前 60 列了事（复核意见第 5 条）。"""
    data = make_wide_xlsx(import_excel.MAX_COLS + 1)
    with pytest.raises(ImportFileError) as excinfo:
        import_excel.build_preview(data, sheet_name="账单", header_row=2, mapping=MAPPING)
    message = str(excinfo.value)
    assert "上限" in message
    assert "截断" in message


def test_wide_sheet_is_flagged_in_inspect_without_columns():
    data = make_wide_xlsx(import_excel.MAX_COLS + 1)
    info = import_excel.inspect_workbook(data, "宽表.xlsx")
    sheet = info["sheets"][0]
    assert sheet["too_wide"] is True
    assert sheet["columns"] == []
    assert "上限" in sheet["error"]


def test_last_supported_column_is_still_read():
    """第 60 列上的交易也要读得到——截断 bug 会让它凭空消失。"""
    keep = (import_excel.MAX_COLS - 5, import_excel.MAX_COLS - 4, import_excel.MAX_COLS - 3, import_excel.MAX_COLS - 2, import_excel.MAX_COLS - 1)
    data = make_wide_xlsx(import_excel.MAX_COLS, keep=keep)
    mapping = {
        "trade_date": keep[0],
        "amount": keep[1],
        "direction": keep[2],
        "status": keep[3],
        "merchant": keep[4],
    }
    result = import_excel.build_preview(data, sheet_name="账单", header_row=2, mapping=mapping)
    assert result["counts"]["parsed"] == 1
    assert result["counts"]["importable"] == 1
    assert result["rows"][0]["values"]["amount_cents"] == 1550


@pytest.mark.parametrize("text", ["NaN", "Infinity", "-Infinity", "nan"])
def test_non_finite_amount_becomes_row_error(text):
    """NaN / Infinity 不能把整份预览打成 500（复核意见第 6 条）。"""
    cents, issues = import_excel.parse_amount_value(text)
    assert cents is None
    assert [issue["code"] for issue in issues] == ["amount_invalid"]


def test_non_finite_amount_does_not_break_other_rows():
    rows = [good_row(金额="NaN"), good_row()]
    result = preview(rows)
    assert result["counts"]["parsed"] == 2
    assert result["rows"][0]["action"] == "needs_fix"
    assert result["rows"][1]["action"] == "import"
    assert result["rows"][0]["values"]["amount_cents"] is None


def test_inspect_sheet_columns_uses_the_given_header_row():
    """手改表头行之后，列名必须是新那一行的（复核意见第 4 条）。"""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "账单"
    worksheet.append(["这是导出说明，不是表头", ""])
    worksheet.append(["交易日期", "金额"])
    worksheet.append([datetime(2025, 9, 2, 10, 0), 8.8])
    buffer = io.BytesIO()
    workbook.save(buffer)
    data = buffer.getvalue()

    guessed = import_excel.inspect_workbook(data, "手改表头.xlsx")
    # 自动猜：第 2 行才像表头
    assert guessed["sheets"][0]["header_row"] == 2

    # 用户偏要把第 1 行当表头：必须按第 1 行重新给列名，而不是沿用第 2 行的
    manual = import_excel.inspect_sheet_columns(data, "账单", 1)
    assert manual["columns"][0]["name"].startswith("这是导出说明")

    result = import_excel.inspect_sheet_columns(data, "账单", 2)
    assert [column["name"] for column in result["columns"]] == ["交易日期", "金额"]
    assert result["mapping_suggestions"]["trade_date"] == 0
    assert result["mapping_suggestions"]["amount"] == 1
    assert result["sample_rows"][0]["cells"][0] == "2025-09-02 10:00:00"


def test_inspect_sheet_columns_rejects_blank_header_and_missing_sheet():
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "账单"
    worksheet.append(["交易时间", "金额"])
    worksheet.append(["", ""])
    buffer = io.BytesIO()
    workbook.save(buffer)
    data = buffer.getvalue()

    with pytest.raises(ImportFileError) as excinfo:
        import_excel.inspect_sheet_columns(data, "账单", 2)
    assert "空的" in str(excinfo.value)

    with pytest.raises(ImportFileError) as excinfo:
        import_excel.inspect_sheet_columns(data, "不存在的表", 1)
    assert "没有名为" in str(excinfo.value)

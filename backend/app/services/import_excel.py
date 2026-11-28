"""Excel 账单解析与标准化（阶段 2A）。

这个模块只做"读文件 → 变成结构化的、可核对的预览行"，**不写数据库**。
真正入库在 2B，由 routers/importer.py 的确认接口调用 transactions.insert_transaction。

设计原则（对应需求第八、五、六节）：
1. 只承诺 .xlsx。扩展名对不上、文件根本不是 xlsx（zip/xlsx 头校验失败）、
   超过大小/行数/列数上限，都直接给出中文理由，不做"尽力而为"的猜测。
2. 单元格内容一律当作**不可信数据**：只读取、不执行公式、不拼 SQL、不渲染 HTML。
   公式单元格一律标为待处理，因为 openpyxl 拿不到可靠的计算结果。
3. 金额用 Decimal 转整数分，拒绝三位小数、负数、0（不取绝对值掩盖收支错误）。
4. 日期只接受明确列出的格式；"03/04/2025" 这种有歧义的写法标为待处理，不猜。
5. 收支方向、交易状态不明确就标待处理，绝不静默当成"成功支出"。
6. 保留 Excel 原始行号，前端据此定位到具体那一行。
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .. import config
from ..categories import CATEGORIES, DEFAULT_CATEGORY
from ..money import MAX_CENTS

# --- 限制（都在提示语里说清楚，避免"为什么我的文件不行"）---

MAX_ROWS = 10_000
# 列数上限：README、前端提示、这里的限制必须是同一个数字，否则会出现"界面说 60 列，
# 实际只读到 40 列"——超出的列被静默切掉，正常交易会凭空消失（复核意见第 5 条）。
MAX_COLS = 60
MAX_SHEETS = 20
SAMPLE_ROWS = 5
# 猜表头时读多少行。也只读这么多行去找表头，和 README 的说明保持一致。
HEADER_SCAN_ROWS = 60

SUPPORTED_SUFFIXES = (".xlsx",)

FIELD_KEYS: list[str] = [
    "trade_date",
    "amount",
    "direction",
    "status",
    "merchant",
    "product",
    "note",
    "nature",
    "platform_category",
    "category",
    "external_id",
]

FIELD_LABELS: dict[str, str] = {
    "trade_date": "交易时间",
    "amount": "金额",
    "direction": "收支方向",
    "status": "交易状态",
    "merchant": "商户 / 交易对方",
    "product": "商品 / 交易摘要",
    "note": "备注",
    "nature": "交易类型（转账、红包、退款…）",
    "platform_category": "平台消费分类",
    "category": "消费分类",
    "external_id": "原始交易编号",
}

# 只在"猜表头"和"猜映射"时用，猜错了用户可以在界面上改。
# 注意几组容易抢列的：
#   「交易类型」是交易性质（微信），「收支」「收/支」才是方向；
#   「交易分类」是平台给的消费分类（支付宝），不是我们自己的九类；
#   「商品说明」（支付宝）/「商品」（微信）是商品名，「备注」是另一列，两者不能合并。
FIELD_KEYWORDS: dict[str, list[str]] = {
    "trade_date": ["交易时间", "交易日期", "付款时间", "创建时间", "记账时间", "日期", "时间"],
    "amount": ["金额", "交易金额", "发生金额", "金额(元)", "金额（元）", "付款金额"],
    "direction": ["收支", "收/支", "收支方向", "收/付", "资金方向", "方向"],
    "status": ["交易状态", "当前状态", "状态", "交易结果"],
    "merchant": ["交易对方", "商户", "对方", "商家", "收款方", "付款方", "交易对象"],
    "product": ["商品说明", "商品名称", "商品", "交易摘要", "摘要", "说明"],
    "note": ["备注", "附言", "交易说明"],
    "nature": ["交易类型", "交易种类"],
    "platform_category": ["交易分类", "平台分类", "消费分类", "分类", "类别"],
    "category": [],
    "external_id": [
        "交易订单号",
        "交易单号",
        "订单号",
        "交易编号",
        "流水号",
        "商家订单号",
        "商户单号",
        "交易号",
    ],
}

# 表头里出现这些词，说明那一行大概不是数据行（说明行/汇总行）
NON_DATA_HINTS = ("合计", "总计", "小计", "说明", "备注：", "以下为", "本表", "导出时间", "账单时间")

DIRECTION_MAP: dict[str, str] = {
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
    "退款成功": "refund",
    "退货": "refund",
    "refund": "refund",
    "转账": "transfer",
    "transfer": "transfer",
    "不计收支": "",
    "其他": "",
}

STATUS_MAP: dict[str, str] = {
    "交易成功": "success",
    "成功": "success",
    "已完成": "success",
    "已收款": "success",
    "退款成功": "success",
    "success": "success",
    "已关闭": "closed",
    "交易关闭": "closed",
    "关闭": "closed",
    "closed": "closed",
    "交易失败": "failed",
    "失败": "failed",
    "failed": "failed",
    "等待付款": "pending",
    "待付款": "pending",
    "处理中": "pending",
    "待确认": "pending",
    "pending": "pending",
}

CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("餐饮", ("食堂", "饭", "外卖", "餐", "餐饮", "美食", "奶茶", "咖啡", "烧烤", "火锅", "面包", "零食", "水果")),
    ("交通", ("地铁", "公交", "打车", "滴滴", "出租", "高铁", "火车", "机票", "单车", "加油", "停车")),
    ("学习", ("书", "文具", "打印", "复印", "课程", "考试", "学费", "培训", "图书馆")),
    ("日用", ("超市", "日用品", "洗", "纸", "宿舍", "家居", "清洁", "百货")),
    ("娱乐社交", ("电影", "游戏", "KTV", "酒吧", "聚会", "会员", "视频", "音乐", "演出", "桌游")),
    ("医疗", ("药", "医院", "挂号", "体检", "诊所", "门诊", "口罩")),
    ("住宿水电", ("房租", "水费", "电费", "物业", "住宿", "宿舍费", "热水")),
    ("通讯", ("话费", "流量", "移动", "联通", "电信", "宽带", "网费")),
]

DATE_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y年%m月%d日 %H:%M:%S",
    "%Y年%m月%d日 %H:%M",
    "%Y年%m月%d日",
    "%Y%m%d",
)

# 形如 03/04/2025（或 3-4-25、带时分秒）：到底是 3 月 4 日还是 4 月 3 日，程序不猜
AMBIGUOUS_DATE = re.compile(
    r"^\s*(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?\s*$"
)
AMOUNT_CHARS = re.compile(r"[\s,，¥￥元+]")


class ImportFileError(ValueError):
    """文件本身有问题（不是某一行的数据问题）。消息直接给用户看。"""


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #


def file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check_suffix(filename: str) -> str:
    name = (filename or "").strip()
    if not name:
        raise ImportFileError("没有收到文件名")
    lowered = name.lower()
    if not lowered.endswith(SUPPORTED_SUFFIXES):
        raise ImportFileError(
            f"目前只支持 .xlsx 文件（收到的是「{name}」）。"
            "可以把 Excel 另存为 .xlsx 再上传；暂不支持 .xls、CSV、PDF。"
        )
    return name


def check_size(data: bytes) -> None:
    limit = config.MAX_XLSX_BYTES
    if len(data) == 0:
        raise ImportFileError("这个文件是空的（0 字节），请确认导出是否成功")
    if len(data) > limit:
        raise ImportFileError(
            f"文件 {len(data) / 1024 / 1024:.1f} MB，超过上限 {limit / 1024 / 1024:.0f} MB。"
            "可以先在 Excel 里只保留需要的几个月再上传。"
        )


def check_zip(data: bytes) -> None:
    """真正的格式校验：xlsx 本质是 zip，光看扩展名不够。"""
    if not data.startswith(b"PK"):
        raise ImportFileError("这个文件不是有效的 .xlsx（文件头不对），可能是把别的格式改了扩展名")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if not any(name.startswith("xl/") for name in names):
                raise ImportFileError("这个文件不是有效的 .xlsx（里面缺少 Excel 必需的内容）")
    except zipfile.BadZipFile as exc:
        raise ImportFileError("这个文件已经损坏，无法解压（可能下载不完整）") from exc


def cell_text(value: Any) -> str:
    """把单元格变成用于展示/比较的短文本。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.10f}".rstrip("0").rstrip(".")
    return str(value).strip()


def _is_blank_row(row: Iterable[Any]) -> bool:
    return all(cell_text(value) == "" for value in row)


def _column_letter(index: int) -> str:
    letters = ""
    current = index
    while current > 0:
        current, remainder = divmod(current - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


# --------------------------------------------------------------------------- #
# 读工作簿
# --------------------------------------------------------------------------- #


def _load(data: bytes):
    try:
        return load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (InvalidFileException, KeyError, OSError, ValueError) as exc:
        raise ImportFileError("这个 .xlsx 打不开，可能是加密文件或结构异常") from exc


def _formula_cells(data: bytes, sheet_name: str) -> set[tuple[int, int]]:
    """第二遍只读不取值，专门找公式单元格（openpyxl 的 data_only 拿不到公式本身）。"""
    found: set[tuple[int, int]] = set()
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception:  # pragma: no cover - 上面已经打开过一次，这里失败不影响主流程
        return found
    try:
        if sheet_name not in workbook.sheetnames:
            return found
        sheet = workbook[sheet_name]
        for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            if row_index > MAX_ROWS + 50:
                break
            for col_index, value in enumerate(row, start=1):
                if isinstance(value, str) and value.startswith("="):
                    found.add((row_index, col_index))
    finally:
        workbook.close()
    return found


def _too_wide_message(width: int, at_least: bool = False) -> str:
    shown = f"至少 {width}" if at_least else f"{width}"
    return (
        f"这个工作表有 {shown} 列，超过 {MAX_COLS} 列的上限。"
        "程序不会替你截断——那样会把真正的交易列悄悄丢掉。"
        "请先在 Excel 里删掉用不到的列（保留日期、金额、方向、状态、商户这几列有内容的列）再导出。"
    )


def _sheet_rows(data: bytes, sheet_name: str, limit: int) -> list[tuple[int, list[Any]]]:
    workbook = _load(data)
    try:
        if sheet_name not in workbook.sheetnames:
            raise ImportFileError(f"这个文件里没有名为「{sheet_name}」的工作表")
        sheet = workbook[sheet_name]
        declared = int(sheet.max_column or 0)
        if declared > MAX_COLS:
            raise ImportFileError(_too_wide_message(declared))
        rows: list[tuple[int, list[Any]]] = []
        for row_index, row in enumerate(
            sheet.iter_rows(values_only=True, max_col=MAX_COLS + 1), start=1
        ):
            cells = list(row)
            # iter_rows(max_col=...) 会把每行都补齐到这么多列，尾部这一堆空单元格要剪掉，
            # 否则表头只有 5 列的文件会凭空多出 55 个"第 N 列"。
            while cells and cell_text(cells[-1]) == "":
                cells.pop()
            if len(cells) > MAX_COLS:
                raise ImportFileError(_too_wide_message(len(cells), at_least=True))
            rows.append((row_index, cells))
            if len(rows) >= limit:
                break
        return rows
    finally:
        workbook.close()


def inspect_workbook(data: bytes, filename: str) -> dict[str, Any]:
    """第一步：只看文件结构（工作表、猜测的表头、前几行样例、表头候选列）。"""
    check_suffix(filename)
    check_size(data)
    check_zip(data)

    workbook = _load(data)
    try:
        names = list(workbook.sheetnames)
        if not names:
            raise ImportFileError("这个文件里一个工作表都没有")
        if len(names) > MAX_SHEETS:
            raise ImportFileError(
                f"这个文件有 {len(names)} 个工作表，超过上限 {MAX_SHEETS} 个。"
                "请先在 Excel 里只保留需要的那一张。"
            )
        sheets: list[dict[str, Any]] = []
        for name in names:
            sheet = workbook[name]
            declared = int(sheet.max_column or 0)
            rows: list[tuple[int, list[Any]]] = []
            too_wide: str | None = None
            if declared > MAX_COLS:
                too_wide = _too_wide_message(declared)
            for row_index, row in enumerate(
                sheet.iter_rows(values_only=True, max_col=MAX_COLS + 1), start=1
            ):
                cells = list(row)
                while cells and cell_text(cells[-1]) == "":
                    cells.pop()
                if len(cells) > MAX_COLS:
                    too_wide = too_wide or _too_wide_message(len(cells), at_least=declared <= MAX_COLS)
                rows.append((row_index, cells))
                if len(rows) >= HEADER_SCAN_ROWS:
                    break
            max_col = max((len(cells) for _, cells in rows), default=0)
            max_col = max(max_col, declared)
            header_index, header_score = guess_header_row([cells for _, cells in rows])
            header_cells = rows[header_index][1] if header_index < len(rows) else []
            columns = [] if too_wide else build_columns(rows, header_index, header_cells)
            sample_rows = [
                {"row_no": row_no, "cells": [cell_text(value) for value in cells]}
                for row_no, cells in rows[header_index + 1 : header_index + 1 + SAMPLE_ROWS]
                if not _is_blank_row(cells)
            ]
            entry: dict[str, Any] = {
                "name": name,
                "max_row": sheet.max_row or len(rows),
                "max_column": max_col,
                "header_row": header_index + 1,
                "header_guess_score": header_score,
                "columns": columns,
                "sample_rows": sample_rows,
            }
            if too_wide:
                entry["too_wide"] = True
                entry["error"] = too_wide
            sheets.append(entry)
    finally:
        workbook.close()

    if len(data) > config.MAX_XLSX_BYTES:  # pragma: no cover - 前面已校验
        raise ImportFileError("文件太大")

    return {
        "filename": filename,
        "size_bytes": len(data),
        "sha256": file_sha256(data),
        "sheets": sheets,
        "limits": {
            "max_bytes": config.MAX_XLSX_BYTES,
            "max_rows": MAX_ROWS,
            "max_columns": MAX_COLS,
            "max_sheets": MAX_SHEETS,
            "supported": [".xlsx"],
            "date_formats": list(DATE_FORMATS),
        },
    }


def build_columns(rows: list[tuple[int, list[Any]]], header_index: int, header_cells: list[Any]) -> list[dict[str, Any]]:
    columns: list[dict[str, Any]] = []
    for offset, cell in enumerate(header_cells):
        name = cell_text(cell)
        if not name and offset > 0 and all(cell_text(c) == "" for c in header_cells[:offset]):
            continue
        samples: list[str] = []
        for _, cells in rows[header_index + 1 :]:
            if offset >= len(cells):
                continue
            text = cell_text(cells[offset])
            if text and text not in samples:
                samples.append(text)
            if len(samples) >= 3:
                break
        columns.append(
            {
                "index": offset,
                "letter": _column_letter(offset + 1),
                "name": name or f"第 {offset + 1} 列",
                "samples": samples,
            }
        )
    return columns


def guess_header_row(rows: list[list[Any]]) -> tuple[int, int]:
    """返回 (行下标 0 基, 命中字段数)。命中越多越像表头。"""
    best_index, best_score = 0, 0
    for index, cells in enumerate(rows[:HEADER_SCAN_ROWS]):
        texts = [cell_text(value) for value in cells]
        score = 0
        for field, keywords in FIELD_KEYWORDS.items():
            for text in texts:
                if text and any(keyword in text for keyword in keywords):
                    score += 1
                    break
        if score > best_score:
            best_index, best_score = index, score
    return best_index, best_score


def suggest_mapping(columns: list[dict[str, Any]]) -> dict[str, int | None]:
    """按表头文字猜每个字段对应哪一列；猜不出就 None，由用户手选。"""
    mapping: dict[str, int | None] = {field: None for field in FIELD_KEYS}
    used: set[int] = set()
    # 先按"关键词越长越具体"排一遍，避免「交易时间」被「时间」抢走
    for field, keywords in FIELD_KEYWORDS.items():
        for keyword in sorted(keywords, key=len, reverse=True):
            hit = next(
                (
                    column
                    for column in columns
                    if column["index"] not in used and keyword in column["name"]
                ),
                None,
            )
            if hit is not None:
                mapping[field] = hit["index"]
                used.add(hit["index"])
                break
    return mapping


def inspect_sheet_columns(data: bytes, sheet_name: str, header_row: int) -> dict[str, Any]:
    """按用户指定的表头行重新取列名与样例（复核意见第 4 条）。

    界面上把表头行从第 1 行改成第 2 行时，如果还拿着上传时按第 1 行算出来的列名，
    用户会照着旧列名去映射，结果全错。所以改表头必须回后端重读一次真实列名。
    """
    if header_row < 1:
        raise ImportFileError("表头行必须从第 1 行开始算")
    if not sheet_name.strip():
        raise ImportFileError("请先选择工作表")
    rows = _sheet_rows(data, sheet_name, header_row + HEADER_SCAN_ROWS)
    if header_row > len(rows):
        raise ImportFileError(f"「{sheet_name}」只有 {len(rows)} 行，你选的第 {header_row} 行没有内容")
    header_cells = rows[header_row - 1][1]
    if not any(cell_text(value).strip() for value in header_cells):
        raise ImportFileError(f"第 {header_row} 行是空的，不像表头，请换一行")
    columns = build_columns(rows, header_row - 1, header_cells)
    return {
        "sheet": sheet_name,
        "header_row": header_row,
        "columns": columns,
        "mapping_suggestions": suggest_mapping(columns),
        "sample_rows": [
            {"row_no": row_no, "cells": [cell_text(value) for value in cells]}
            for row_no, cells in rows[header_row : header_row + SAMPLE_ROWS]
            if not _is_blank_row(cells)
        ],
    }


# --------------------------------------------------------------------------- #
# 单元格 → 标准值
# --------------------------------------------------------------------------- #


def _issue(code: str, level: str, field: str | None, message: str) -> dict[str, Any]:
    return {"code": code, "level": level, "field": field, "message": message}


def parse_date_value(value: Any) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    """返回 (日期 YYYY-MM-DD, 时间 HH:MM:SS 或 None, issues)。"""
    issues: list[dict[str, Any]] = []
    if value is None or cell_text(value) == "":
        return None, None, [_issue("date_missing", "error", "trade_date", "这一行没有日期，需要你补上")]
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d"), value.strftime("%H:%M:%S"), issues
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d"), None, issues

    text = cell_text(value)
    if AMBIGUOUS_DATE.match(text):
        return None, None, [
            _issue(
                "date_ambiguous",
                "error",
                "trade_date",
                f"「{text}」看不出是几月几号（可能是 3 月 4 日，也可能是 4 月 3 日），请手动选择日期",
            )
        ]
    for fmt in DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        time_part = parsed.strftime("%H:%M:%S") if ("%H" in fmt) else None
        return parsed.strftime("%Y-%m-%d"), time_part, issues
    return None, None, [
        _issue(
            "date_invalid",
            "error",
            "trade_date",
            f"「{text}」不是支持的日期格式（支持 2025-09-05、2025/9/5、2025.09.05、2025年9月5日 等）",
        )
    ]


def parse_amount_value(value: Any) -> tuple[int | None, list[dict[str, Any]]]:
    if value is None or cell_text(value) == "":
        return None, [_issue("amount_missing", "error", "amount", "这一行没有金额，无法导入")]
    raw = cell_text(value)
    if isinstance(value, bool):  # openpyxl 里 TRUE/FALSE 会变成 bool
        return None, [_issue("amount_invalid", "error", "amount", "金额看起来是 TRUE/FALSE，不是数字")]

    text = AMOUNT_CHARS.sub("", raw)
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    if text in ("", "-", "+", "."):
        return None, [_issue("amount_invalid", "error", "amount", f"「{raw}」不是有效的金额")]
    negative = text.startswith("-")
    try:
        amount = Decimal(text.lstrip("-"))
    except InvalidOperation:
        return None, [_issue("amount_invalid", "error", "amount", f"「{raw}」不是有效的金额")]
    # NaN / Infinity 能被 Decimal 解析，但后面算指数、算分都会抛异常（复核意见第 6 条），
    # 所以先挡掉，让它变成这一行可理解的错误，而不是整份预览 500。
    if not amount.is_finite():
        return None, [
            _issue(
                "amount_invalid",
                "error",
                "amount",
                f"「{raw}」不是一个正常的数字（NaN、Infinity 这类值不能当金额）",
            )
        ]
    if negative:
        return None, [
            _issue(
                "amount_negative",
                "error",
                "amount",
                f"金额是负数（{raw}）。程序不会自动取绝对值，请确认这是支出还是退款，改对方向和金额",
            )
        ]
    if amount == 0:
        return None, [_issue("amount_zero", "error", "amount", "金额是 0，没有可导入的金额")]
    if -amount.as_tuple().exponent > 2:
        return None, [
            _issue("amount_decimals", "error", "amount", f"「{raw}」超过两位小数，请确认精确金额")
        ]
    cents = int((amount * 100).to_integral_value())
    if cents > MAX_CENTS:
        return None, [
            _issue("amount_too_large", "error", "amount", f"「{raw}」超过单笔上限 {MAX_CENTS / 100:,.2f} 元")
        ]
    return cents, []


def parse_direction_value(value: Any) -> tuple[str | None, list[dict[str, Any]]]:
    text = cell_text(value)
    if text == "":
        return None, [_issue("direction_missing", "error", "direction", "这一行没有收支方向")]
    key = DIRECTION_MAP.get(text)
    if key is None:
        lowered = text.lower()
        key = DIRECTION_MAP.get(lowered)
    if key:
        return key, []
    if text in DIRECTION_MAP and DIRECTION_MAP[text] == "":
        return None, [
            _issue(
                "direction_ambiguous",
                "error",
                "direction",
                f"「{text}」既不算收入也不算支出（常见于转账、理财、提现），需要你确认它属于哪一种",
            )
        ]
    return None, [
        _issue(
            "direction_unknown",
            "error",
            "direction",
            f"看不懂收支方向「{text}」，可选：支出 / 收入 / 退款 / 转账",
        )
    ]


def parse_status_value(value: Any) -> tuple[str | None, list[dict[str, Any]]]:
    text = cell_text(value)
    if text == "":
        return None, [_issue("status_missing", "error", "status", "这一行没有交易状态")]
    key = STATUS_MAP.get(text) or STATUS_MAP.get(text.lower())
    if key:
        return key, []
    return None, [
        _issue(
            "status_unknown",
            "error",
            "status",
            f"看不懂交易状态「{text}」，可选：成功 / 待确认 / 失败 / 已关闭",
        )
    ]


def guess_category(*texts: str) -> str:
    """只在用户没给分类、且没有默认分类时用：按商户/摘要里的关键词猜一个。"""
    blob = " ".join(text for text in texts if text)
    if not blob:
        return DEFAULT_CATEGORY
    for category, keywords in CATEGORY_RULES:
        if any(keyword in blob for keyword in keywords):
            return category
    return DEFAULT_CATEGORY


def normalize_category_value(value: Any) -> tuple[str | None, list[dict[str, Any]]]:
    text = cell_text(value)
    if text == "":
        return None, []
    if text in CATEGORIES:
        return text, []
    hinted = guess_category(text)
    if hinted != DEFAULT_CATEGORY:
        # 像「餐饮美食」这种能被关键词认出来的，直接采用并留一条提示，不挡导入
        return hinted, [
            _issue(
                "category_guessed",
                "info",
                "category",
                f"分类「{text}」按「{hinted}」处理（可以手动改）",
            )
        ]
    return None, [
        _issue(
            "category_unknown",
            "warn",
            "category",
            f"分类「{text}」不在现有分类里，导入后请手动选一个（默认放「{hinted}」）",
        )
    ]


# --------------------------------------------------------------------------- #
# 预览
# --------------------------------------------------------------------------- #


def looks_like_summary_row(cells: list[Any], date_index: int | None, amount_index: int | None) -> str | None:
    """返回跳过原因；不是汇总/说明行就返回 None。"""
    texts = [cell_text(value) for value in cells if cell_text(value) != ""]
    if not texts:
        return "空行"
    head = " ".join(texts[:4])
    date_text = cell_text(cells[date_index]) if date_index is not None and date_index < len(cells) else ""
    amount_text = cell_text(cells[amount_index]) if amount_index is not None and amount_index < len(cells) else ""
    has_hint = any(hint in head for hint in NON_DATA_HINTS)
    if has_hint and any(hint in amount_text for hint in ("合计", "总计", "小计")):
        return f"看起来是汇总行（金额列写着「{amount_text}」）"
    if has_hint:
        # 日期列不像日期，又出现"合计/小计/说明"这类词 → 当说明行跳过
        parsed_date, _, date_issues = parse_date_value(date_text) if date_text else (None, None, [])
        if parsed_date is None:
            return f"看起来是说明行或汇总行（「{head[:20]}」）"
    if date_text == "" and amount_text == "":
        return "这一行既没有日期也没有金额"
    return None


def build_preview(
    data: bytes,
    *,
    sheet_name: str,
    header_row: int,
    mapping: dict[str, int | None],
    defaults: dict[str, str] | None = None,
    formula_source: bool = True,
    platform: str | None = None,
    filename: str = "",
) -> dict[str, Any]:
    """把工作表按映射标准化成预览行。header_row 是 Excel 里的行号（1 基）。

    platform 由用户指定时优先用它（用户比程序更清楚这份账单从哪来）；
    没指定就按表头猜，猜不出来用 unknown —— 不硬套某个平台的规则。
    """
    # 局部导入：platform / category_rules 反过来要用本文件的 cell_text、_issue
    from . import platform as platform_mod
    from . import category_rules

    defaults = defaults or {}
    if header_row < 1:
        raise ImportFileError("表头行必须从第 1 行开始算")
    if sheet_name.strip() == "":
        raise ImportFileError("请先选择工作表")

    rows = _sheet_rows(data, sheet_name, MAX_ROWS + 200)
    if header_row > len(rows):
        raise ImportFileError(
            f"「{sheet_name}」只有 {len(rows)} 行，你选的第 {header_row} 行没有内容"
        )
    header_cells = rows[header_row - 1][1]
    headers = [cell_text(value) or f"第 {index + 1} 列" for index, value in enumerate(header_cells)]
    if not any(name.strip() for name in headers):
        raise ImportFileError(f"第 {header_row} 行是空的，不像表头，请换一行")

    detected = {
        "platform": platform or "unknown",
        "label": platform_mod.PLATFORM_LABELS.get(platform or "unknown", "不确定"),
        "evidence": "你手动指定的平台" if platform else "还没有判断",
    }
    if not platform:
        detected = platform_mod.detect_platform(headers, filename)
    platform_key = detected["platform"]

    formulas = _formula_cells(data, sheet_name) if formula_source else set()
    default_direction = (defaults.get("direction") or "").strip() or None
    default_status = (defaults.get("status") or "").strip() or None
    default_category = (defaults.get("category") or "").strip() or None

    data_rows = rows[header_row:]
    if len(data_rows) > MAX_ROWS:
        raise ImportFileError(
            f"这个工作表有 {len(data_rows)} 行数据，超过单次上限 {MAX_ROWS} 行。"
            "请拆分文件，或先在 Excel 里删掉不需要的部分再上传。"
        )

    preview_rows: list[dict[str, Any]] = []
    counts = {
        "parsed": 0,
        "importable": 0,
        "needs_fix": 0,
        "skipped": 0,
        "defaulted": {"direction": 0, "status": 0, "category": 0},
    }
    missing_required = [
        FIELD_LABELS["trade_date"] if mapping.get("trade_date") is None else "",
        FIELD_LABELS["amount"] if mapping.get("amount") is None else "",
    ]
    missing_required = [name for name in missing_required if name]

    for row_no, cells in data_rows:
        if _is_blank_row(cells):
            continue
        skip_reason = looks_like_summary_row(cells, mapping.get("trade_date"), mapping.get("amount"))
        if skip_reason:
            counts["parsed"] += 1
            counts["skipped"] += 1
            preview_rows.append(
                {
                    "row_no": row_no,
                    "action": "skip",
                    "values": {},
                    "issues": [_issue("row_skipped", "info", None, skip_reason)],
                    "use_defaults": [],
                }
            )
            continue

        counts["parsed"] += 1
        issues: list[dict[str, Any]] = []
        used_defaults: list[str] = []
        values: dict[str, Any] = {
            "trade_date": None,
            "trade_time": None,
            "amount_cents": None,
            "direction": None,
            "status": None,
            "nature": None,
            "merchant": "",
            "product": "",
            "category": None,
            "category_source": None,
            "category_reason": "",
            "note": "",
            "external_id": None,
        }

        def raw(field: str) -> Any:
            index = mapping.get(field)
            if index is None or index >= len(cells):
                return None
            if (row_no, index + 1) in formulas:
                issues.append(
                    _issue(
                        "formula_cell",
                        "error",
                        field,
                        f"{FIELD_LABELS[field]}是公式单元格，程序不执行 Excel 公式，"
                        "请把这个单元格改成具体数值（或在 Excel 里复制 → 选择性粘贴为值）",
                    )
                )
                return None
            return cells[index]

        date_value = raw("trade_date")
        parsed_date, parsed_time, date_issues = parse_date_value(date_value)
        values["trade_date"], values["trade_time"] = parsed_date, parsed_time
        issues.extend(date_issues)

        amount_value = raw("amount")
        cents, amount_issues = parse_amount_value(amount_value)
        values["amount_cents"] = cents
        issues.extend(amount_issues)

        # 交易性质（支付宝取自「交易分类」，微信取自「交易类型」）——只标性质，不替用户决定算不算消费
        status_value = raw("status")
        status_text = cell_text(status_value)
        nature_text = cell_text(raw("nature"))
        platform_cat_text = cell_text(raw("platform_category"))
        nature_source = nature_text or platform_cat_text
        parsed_nature, _nature_reason = platform_mod.parse_nature(nature_source, platform_key)
        # 「退款成功」是平台给退款记录本身的状态：这笔钱是退回来的，不是消费
        refund_record = "退款成功" in status_text
        if refund_record and parsed_nature not in ("transfer", "redpacket", "internal", "topup", "withdraw"):
            parsed_nature = "refund"
        # 「已全额退款」写在原支出那一行上：钱确实花过，也退了，但不在这里替用户改性质
        refunded_marker = "已全额退款" in status_text and not refund_record
        values["nature"] = parsed_nature

        direction_value = raw("direction")
        parsed_direction, direction_issues, _direction_note = platform_mod.resolve_direction(
            direction_value, platform=platform_key, nature=parsed_nature, status=None
        )
        if parsed_direction is None and cell_text(direction_value) == "" and default_direction:
            values["direction"] = default_direction
            used_defaults.append("direction")
            counts["defaulted"]["direction"] += 1
            issues.extend([issue for issue in direction_issues if issue["level"] != "error"])
        else:
            values["direction"] = parsed_direction
            issues.extend(direction_issues)

        # 红包退回、转账退回：钱确实回到了口袋，但退的不是消费（2C 验收问题二）。
        # 这类行统一记成「退款」方向，性质仍然是红包/转账，统计时只进"非消费资金退回"，
        # 不抵扣消费、也不进分类占比。
        raw_direction_text = cell_text(direction_value)
        refund_row = refund_record or (
            refunded_marker and raw_direction_text in ("收入", "收", "+")
        )
        if refund_row and parsed_nature in ("transfer", "redpacket"):
            values["direction"] = "refund"
            issues.append(
                _issue(
                    "refund_non_consumption",
                    "info",
                    "nature",
                    f"这是一笔{platform_mod.NATURE_LABELS.get(parsed_nature, parsed_nature)}退回："
                    "金额记在「退款」里，但它不是消费退款，不会抵扣消费合计或分类占比",
                )
            )
        elif values["direction"] == "refund" and not parsed_nature:
            # 表格明确把这一行标成退款，但没给交易类型（或者导入时没映射那一列）：
            # 没有任何"这是红包/转账"的证据，按历史口径记成消费退款，并在性质里写清楚。
            values["nature"] = "refund"
            parsed_nature = "refund"
            issues.append(
                _issue(
                    "refund_assumed_consumption",
                    "info",
                    "nature",
                    "这一行没有交易类型，程序按「消费退款」处理；"
                    "如果退的是红包或转账，把性质改成对应项，它就不会抵扣消费",
                )
            )

        if cell_text(status_value) == "" and default_status:
            values["status"] = default_status
            used_defaults.append("status")
            counts["defaulted"]["status"] += 1
        else:
            parsed_status, status_issues, _status_note = platform_mod.resolve_status(
                status_value, platform=platform_key, nature=parsed_nature
            )
            values["status"] = parsed_status
            issues.extend(status_issues)
        if refunded_marker:
            issues.append(
                _issue(
                    "status_refunded_marker",
                    "info",
                    "status",
                    "平台在这行标了「已全额退款」：钱确实付过，也已经退回来了。"
                    "如果同一份账单里有对应的退款记录，退款会抵减同类支出；"
                    "没有对应记录时，请按上一步的退款提示处理",
                )
            )

        merchant = cell_text(raw("merchant"))
        product = cell_text(raw("product"))
        note = cell_text(raw("note"))
        external_id = cell_text(raw("external_id")) or None
        values["merchant"] = merchant
        values["product"] = product
        values["note"] = note
        values["external_id"] = external_id

        # 分类：文件自带明确分类 → 平台别名 → 关键词规则 → 其他（每条都带来源和原因）
        category_value = cell_text(raw("category"))
        alias, _alias_text = platform_mod.platform_category_alias(platform_cat_text, platform_key)
        if alias == "其他":
            # 平台分类只映射到"其他"时没有信息量，继续看商户/商品，别把 43 行都糊成同一类
            alias = None
        if category_value and category_value in CATEGORIES:
            values["category"] = category_value
            values["category_source"] = "platform"
            values["category_reason"] = f"文件里的分类列写的是「{category_value}」"
        else:
            suggested = category_rules.suggest_category(
                [merchant, product, note],
                platform_category=platform_cat_text or category_value,
                platform_alias=alias,
            )
            if category_value == "" and default_category and suggested["source"] == "default":
                values["category"] = default_category
                values["category_source"] = "user"
                values["category_reason"] = "按你设置的整批默认分类"
                used_defaults.append("category")
                counts["defaulted"]["category"] += 1
            else:
                values["category"] = suggested["category"]
                values["category_source"] = suggested["source"]
                values["category_reason"] = suggested["reason"]
                if category_value and suggested["source"] in ("platform", "rule"):
                    # 平台分类和我们的九类字面上对得上（餐饮美食 → 餐饮）就只提示；
                    # 完全对不上（比如文件写「量子纠缠」，靠商户关键词猜到餐饮）就升级成 warn：
                    # 这种时候必须让用户自己确认一次，别让程序替他把账归错。
                    related = any(char in category_value for char in suggested["category"])
                    issues.append(
                        _issue(
                            "category_guessed" if related else "category_unknown",
                            "info" if related else "warn",
                            "category",
                            f"分类「{category_value}」按「{suggested['category']}」处理"
                            f"（{suggested['reason']}），可以手动改",
                        )
                    )
                elif category_value:
                    issues.append(
                        _issue(
                            "category_unknown",
                            "warn",
                            "category",
                            f"分类「{category_value}」不在现有分类里，先放在「{suggested['category']}」，导入后请手动选一个",
                        )
                    )
                elif suggested["source"] == "default":
                    issues.append(
                        _issue(
                            "category_default",
                            "info",
                            "category",
                            f"{suggested['reason']}",
                        )
                    )

        has_error = any(issue["level"] == "error" for issue in issues)
        action = "needs_fix" if has_error else "import"
        counts["needs_fix" if has_error else "importable"] += 1
        preview_rows.append(
            {
                "row_no": row_no,
                "action": action,
                "values": values,
                "issues": issues,
                "use_defaults": used_defaults,
            }
        )

    return {
        "sheet": sheet_name,
        "header_row": header_row,
        "headers": headers,
        "mapping": mapping,
        "defaults": defaults,
        "platform": detected,
        "rows": preview_rows,
        "counts": counts,
        "missing_required": missing_required,
        "limits": {"max_rows": MAX_ROWS, "max_columns": MAX_COLS},
    }

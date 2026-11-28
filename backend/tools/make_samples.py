r"""生成模拟账单样例（.xlsx）。

只用 openpyxl，不依赖 pandas。运行方式（在项目根目录）：

    & "backend\.venv\Scripts\python.exe" backend\tools\make_samples.py

注意：这里生成的是**我们自己编的模拟数据**，不是支付宝官方导出格式，
文件名和表内都写着"模拟"，导出给同学时不要删掉这些字样。
"""

from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "samples"

HEADER_FILL = PatternFill("solid", fgColor="E8F1ED")
HEADER_FONT = Font(bold=True, color="14342C")
NOTE_FONT = Font(italic=True, color="7A7A7A")


def _style_header(sheet, row: int, columns: int) -> None:
    for col in range(1, columns + 1):
        cell = sheet.cell(row=row, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center")


def make_internal() -> Path:
    """内部统一格式：表头在第 1 行，字段与程序内部模型一一对应。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "账单明细"

    headers = ["交易时间", "金额", "收支方向", "交易状态", "商户", "分类", "备注", "原始交易号"]
    sheet.append(headers)
    _style_header(sheet, 1, len(headers))

    rows = [
        (datetime(2025, 9, 1, 12, 10), 15.5, "支出", "成功", "三食堂二楼", "餐饮", "午饭", "SIM-INT-0001"),
        (datetime(2025, 9, 1, 18, 40), 12.0, "支出", "成功", "一号食堂", "餐饮", "晚饭", "SIM-INT-0002"),
        (datetime(2025, 9, 2, 8, 5), 3.0, "支出", "成功", "地铁 1 号线", "交通", "去实习", "SIM-INT-0003"),
        (datetime(2025, 9, 2, 19, 20), 28.9, "支出", "成功", "打印店", "学习", "打印课程材料", "SIM-INT-0004"),
        (datetime(2025, 9, 3, 21, 15), 45.0, "支出", "成功", "校园超市", "日用", "洗发水、纸巾", "SIM-INT-0005"),
        (datetime(2025, 9, 4, 13, 0), 32.0, "支出", "成功", "奶茶店", "餐饮", "和同学一起", "SIM-INT-0006"),
        (datetime(2025, 9, 5, 20, 30), 68.0, "支出", "成功", "电影院", "娱乐社交", "看电影", "SIM-INT-0007"),
        (datetime(2025, 9, 6, 10, 0), 300.0, "支出", "成功", "教材书店", "学习", "专业课教材", "SIM-INT-0008"),
        (datetime(2025, 9, 7, 9, 30), 1500.0, "收入", "成功", "家里转账", "其他", "这个月生活费", "SIM-INT-0009"),
        (datetime(2025, 9, 8, 11, 0), 39.9, "支出", "成功", "视频会员", "娱乐社交", "月度会员", "SIM-INT-0010"),
        (datetime(2025, 9, 9, 16, 20), 39.9, "退款", "成功", "视频会员", "娱乐社交", "会员退款", "SIM-INT-0011"),
        (datetime(2025, 9, 10, 8, 0), 200.0, "转账", "成功", "同学代付", "其他", "帮同学垫付后转回", "SIM-INT-0012"),
        (datetime(2025, 9, 11, 12, 0), 22.0, "支出", "待确认", "外卖平台", "餐饮", "订单还在路上", "SIM-INT-0013"),
        (datetime(2025, 9, 12, 12, 0), 19.9, "支出", "失败", "外卖平台", "餐饮", "支付失败", "SIM-INT-0014"),
        (datetime(2025, 9, 13, 12, 0), 25.0, "支出", "已关闭", "外卖平台", "餐饮", "订单被取消", "SIM-INT-0015"),
        (datetime(2025, 9, 14, 15, 0), 12.5, "支出", "成功", "校园网", "通讯", "流量包", "SIM-INT-0016"),
    ]
    for row in rows:
        sheet.append(list(row))

    # 尾部汇总行：真实导出里很常见，程序会识别成"跳过"并说明原因
    sheet.append([])
    sheet.append(["合计", 2345.7, "", "", "这一行是汇总，不是交易", "", "程序会跳过这一行", ""])
    summary_row = sheet.max_row
    sheet.cell(row=summary_row, column=1).font = NOTE_FONT
    sheet.cell(row=summary_row, column=6).font = NOTE_FONT
    sheet.cell(row=summary_row, column=8).font = NOTE_FONT

    for row in range(2, summary_row + 1):
        sheet.cell(row=row, column=1).number_format = "yyyy-mm-dd hh:mm"
        sheet.cell(row=row, column=2).number_format = "#,##0.00"

    widths = [18, 10, 10, 10, 20, 12, 22, 18]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width

    path = SAMPLES / "模拟账单_内部统一格式.xlsx"
    workbook.save(path)
    return path


def make_alipay_style() -> Path:
    """模拟"支付宝风格"的表头：两行说明 + 表头在第 3 行 + 一列合并方向。

    这**不是**支付宝官方导出格式，只是按常见字段拼出来的模拟样式，
    用来验证"表头不在第一行""方向/状态写法不同"的处理。
    """
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "账单明细"

    sheet["A1"] = "模拟数据：以下内容由「花有数」团队自行编造，仅用于测试导入流程，不是任何人的真实账单。"
    sheet["A1"].font = NOTE_FONT
    sheet["A2"] = "这一行是说明行，程序不会把它当成交易；表头在第 3 行。"
    sheet["A2"].font = NOTE_FONT

    headers = ["交易时间", "交易分类", "交易对方", "商品说明", "收/支", "金额", "收/付款方式", "交易状态", "交易订单号"]
    sheet.append(headers)
    _style_header(sheet, 3, len(headers))

    rows = [
        ("2025-09-01 12:31:08", "餐饮美食", "三食堂二楼", "午饭", "支出", "15.50", "余额", "交易成功", "SIM-ALI-1001"),
        ("2025-09-02 08:12:44", "交通出行", "地铁 1 号线", "乘车码", "支出", "3.00", "余额", "交易成功", "SIM-ALI-1002"),
        ("2025/9/3 19:22:10", "日用百货", "校园超市", "洗发水", "支出", 45, "花呗", "交易成功", "SIM-ALI-1003"),
        ("2025-09-04 21:05:31", "餐饮美食", "奶茶店", "芋泥波波", "支出", "￥18.00", "余额", "交易成功", "SIM-ALI-1004"),
        ("2025-09-05 10:00:00", "转账红包", "同学 A", "代付后转回", "不计收支", "200.00", "余额", "交易成功", "SIM-ALI-1005"),
        ("2025-09-06 15:40:12", "退款", "教材书店", "退货退款", "不计收支", "68.00", "余额", "退款成功", "SIM-ALI-1006"),
        ("2025-09-07 09:15:00", "转账红包", "家里", "生活费", "收入", "1,500.00", "余额", "交易成功", "SIM-ALI-1007"),
        ("2025-09-08 23:59:59", "餐饮美食", "外卖平台", "夜宵", "支出", "22.80", "余额", "交易关闭", "SIM-ALI-1008"),
        ("2025-09-09 12:30:00", "餐饮美食", "外卖平台", "午饭", "支出", "19.90", "余额", "等待付款", "SIM-ALI-1009"),
        ("03/04/2025 18:00:00", "餐饮美食", "校外餐厅", "日期写法有歧义", "支出", "36.00", "余额", "交易成功", "SIM-ALI-1010"),
        ("2025-09-11 12:00:00", "通讯缴费", "运营商", "话费", "支出", "50.00", "余额", "交易成功", ""),
        ("2025-09-12 12:00:00", "其他", "未知商户", "金额小数超过两位", "支出", "12.345", "余额", "交易成功", "SIM-ALI-1012"),
    ]
    for row in rows:
        sheet.append(list(row))

    widths = [20, 14, 16, 20, 10, 12, 12, 12, 20]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width

    path = SAMPLES / "模拟账单_支付宝风格_非官方.xlsx"
    workbook.save(path)
    return path


def main() -> int:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    created = [make_internal(), make_alipay_style()]
    for path in created:
        print(f"已生成：{path.name}（{path.stat().st_size} 字节）")
    today = date.today().isoformat()
    print(f"生成日期：{today}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

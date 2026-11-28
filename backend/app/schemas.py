"""接口的输入校验（Pydantic）。金额一律是整数分，日期一律 YYYY-MM-DD。"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .categories import CATEGORIES
from .money import MAX_CENTS
from .services.import_excel import MAX_COLS


def _check_date(value: str, field: str) -> str:
    text = (value or "").strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{field} 需要是 YYYY-MM-DD 格式的日期")
    return parsed.isoformat()


class NecessaryItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    category: str
    amount_cents: int = Field(ge=0, le=MAX_CENTS)

    @field_validator("category")
    @classmethod
    def _cat(cls, value: str) -> str:
        if value not in CATEGORIES:
            raise ValueError("请选择一个已有的消费分类")
        return value

    @field_validator("name")
    @classmethod
    def _trim(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("必要支出的名称不能为空")
        return text


class CategoryBudgetIn(BaseModel):
    category: str
    amount_cents: int = Field(ge=0, le=MAX_CENTS)

    @field_validator("category")
    @classmethod
    def _cat(cls, value: str) -> str:
        if value not in CATEGORIES:
            raise ValueError("请选择一个已有的消费分类")
        return value


class PlanIn(BaseModel):
    mode: Literal["total", "remaining"]
    start_date: str
    end_date: str
    baseline_date: str | None = None
    include_baseline_day: bool | None = None
    opening_cents: int = Field(ge=0, le=MAX_CENTS)
    savings_goal_cents: int = Field(default=0, ge=0, le=MAX_CENTS)
    buffer_cents: int = Field(default=0, ge=0, le=MAX_CENTS)
    focus_categories: list[str] = Field(default_factory=list)
    necessary: list[NecessaryItemIn] = Field(default_factory=list)
    category_budgets: list[CategoryBudgetIn] = Field(default_factory=list)

    @field_validator("start_date", "end_date")
    @classmethod
    def _dates(cls, value: str) -> str:
        return _check_date(value, "日期")

    @field_validator("baseline_date")
    @classmethod
    def _baseline(cls, value: str | None) -> str | None:
        return _check_date(value, "基线日") if value else None

    @field_validator("focus_categories")
    @classmethod
    def _focus(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for value in values:
            if value not in CATEGORIES:
                raise ValueError("重点控制类别必须是已有分类")
            if value not in out:
                out.append(value)
        if len(out) > 2:
            raise ValueError("重点控制类别最多选两个")
        return out

    @model_validator(mode="after")
    def _whole(self) -> "PlanIn":
        if self.end_date < self.start_date:
            raise ValueError("计划结束日期不能早于开始日期")

        if self.mode == "total":
            self.baseline_date = self.baseline_date or self.start_date
            if self.include_baseline_day is None:
                self.include_baseline_day = True
        else:
            if not self.baseline_date:
                raise ValueError("余额口径需要填写基线日（也就是你填写当前余额的那一天）")
            if self.include_baseline_day is None:
                self.include_baseline_day = False

        if not (self.start_date <= self.baseline_date <= self.end_date):
            raise ValueError("基线日需要落在计划起止日期之间")

        necessary_cats = [item.category for item in self.necessary]
        if len(necessary_cats) != len(set(necessary_cats)):
            raise ValueError("同一个类别只能有一条必要支出，请合并后再保存")

        budget_cats = [item.category for item in self.category_budgets]
        if len(budget_cats) != len(set(budget_cats)):
            repeated = sorted({cat for cat in budget_cats if budget_cats.count(cat) > 1})
            raise ValueError(
                "同一个类别只能设一条分类预算，请把重复的合并后再保存：" + "、".join(repeated)
            )

        overlap = set(necessary_cats) & set(budget_cats)
        if overlap:
            raise ValueError(
                "这些类别已经是必要支出，不能再单独设分类预算：" + "、".join(sorted(overlap))
            )
        return self


class PlanPreviewIn(PlanIn):
    """预算重算预览：参数与保存一致，但不写库。"""


NATURES = ("consumption", "transfer", "redpacket", "refund", "topup", "withdraw", "internal", "other")


class TransactionIn(BaseModel):
    trade_date: str
    amount_cents: int = Field(gt=0, le=MAX_CENTS)
    direction: Literal["expense", "income", "refund", "transfer"] = "expense"
    status: Literal["success", "pending", "failed", "closed"] = "success"
    merchant: str = Field(default="", max_length=60)
    product: str = Field(default="", max_length=80)
    category: str = "其他"
    # 交易性质：手动记账默认就是"消费"，转账/红包这些要用户自己选
    nature: Literal["consumption", "transfer", "redpacket", "refund", "topup", "withdraw", "internal", "other"] = "consumption"
    note: str = Field(default="", max_length=120)
    # 余额口径归属：NULL=自动判断；1=已含在余额里（不扣）；0=余额之后的新支出（要扣）
    snapshot_excluded: int | None = Field(default=None, ge=0, le=1)
    client_request_id: str | None = Field(default=None, max_length=64)

    @field_validator("trade_date")
    @classmethod
    def _date(cls, value: str) -> str:
        return _check_date(value, "交易日期")

    @field_validator("category")
    @classmethod
    def _cat(cls, value: str) -> str:
        if value not in CATEGORIES:
            raise ValueError("请选择一个已有的消费分类")
        return value

    @field_validator("merchant", "note", "product")
    @classmethod
    def _trim(cls, value: str) -> str:
        return value.strip()


class TransactionPatch(BaseModel):
    trade_date: str | None = None
    amount_cents: int | None = Field(default=None, gt=0, le=MAX_CENTS)
    direction: Literal["expense", "income", "refund", "transfer"] | None = None
    status: Literal["success", "pending", "failed", "closed"] | None = None
    merchant: str | None = Field(default=None, max_length=60)
    product: str | None = Field(default=None, max_length=80)
    category: str | None = None
    nature: Literal["consumption", "transfer", "redpacket", "refund", "topup", "withdraw", "internal", "other"] | None = None
    note: str | None = Field(default=None, max_length=120)
    # 传 null 表示"回到自动判断"；不传这个字段表示"不改"
    snapshot_excluded: int | None = Field(default=None, ge=0, le=1)

    @field_validator("trade_date")
    @classmethod
    def _date(cls, value: str | None) -> str | None:
        return _check_date(value, "交易日期") if value else None

    @field_validator("category")
    @classmethod
    def _cat(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value not in CATEGORIES:
            raise ValueError("请选择一个已有的消费分类")
        return value


class PurchasePreviewIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    price_cents: int = Field(gt=0, le=MAX_CENTS)
    category: str
    purpose: str = Field(default="", max_length=200)
    urgency: Literal["", "low", "medium", "high"] = ""
    has_alternative: bool = False
    planned_date: str | None = None

    @field_validator("category")
    @classmethod
    def _cat(cls, value: str) -> str:
        if value not in CATEGORIES:
            raise ValueError("请选择一个已有的消费分类")
        return value

    @field_validator("planned_date")
    @classmethod
    def _date(cls, value: str | None) -> str | None:
        return _check_date(value, "预计购买日期") if value else None

    @field_validator("name", "purpose")
    @classmethod
    def _trim(cls, value: str) -> str:
        return value.strip()


class PurchaseConfirmIn(PurchasePreviewIn):
    client_request_id: str = Field(min_length=8, max_length=64)
    purchase_date: str | None = None

    @field_validator("purchase_date")
    @classmethod
    def _pdate(cls, value: str | None) -> str | None:
        return _check_date(value, "购买日期") if value else None


class ClearDataIn(BaseModel):
    scope: Literal["bills", "plan", "all"]
    confirm_text: str

    @model_validator(mode="after")
    def _confirm(self) -> "ClearDataIn":
        if self.confirm_text.strip() != "清空":
            raise ValueError("请在弹出的确认框里输入「清空」两个字再提交")
        return self


# --------------------------------------------------------------------------- #
# Excel 导入（阶段 2A：只做解析与预览，不写账本）
# --------------------------------------------------------------------------- #

IMPORT_FIELD_KEYS = (
    "trade_date",
    "amount",
    "direction",
    "status",
    "merchant",
    "product",
    "category",
    "note",
    "external_id",
    "nature",
    "platform_category",
)


class ImportMappingIn(BaseModel):
    """每个字段对应 Excel 里的第几列（0 基）；None 表示没有这一列。"""

    trade_date: int | None = Field(default=None, ge=0)
    amount: int | None = Field(default=None, ge=0)
    direction: int | None = Field(default=None, ge=0)
    status: int | None = Field(default=None, ge=0)
    merchant: int | None = Field(default=None, ge=0)
    product: int | None = Field(default=None, ge=0)
    category: int | None = Field(default=None, ge=0)
    note: int | None = Field(default=None, ge=0)
    external_id: int | None = Field(default=None, ge=0)
    nature: int | None = Field(default=None, ge=0)
    platform_category: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _unique_columns(self) -> "ImportMappingIn":
        used: dict[int, str] = {}
        labels = {
            "trade_date": "交易时间",
            "amount": "金额",
            "direction": "收支方向",
            "status": "交易状态",
            "merchant": "商户",
            "product": "商品说明",
            "category": "分类",
            "note": "备注",
            "external_id": "原始交易编号",
            "nature": "交易类型",
            "platform_category": "平台消费分类",
        }
        for field in IMPORT_FIELD_KEYS:
            column = getattr(self, field)
            if column is None:
                continue
            if column >= MAX_COLS:
                raise ValueError(
                    f"「{labels[field]}」的列号 {column} 超出范围：最多支持 {MAX_COLS} 列（列号 0–{MAX_COLS - 1}）"
                )
            if column in used:
                raise ValueError(
                    f"第 {column + 1} 列不能同时映射给「{labels[used[column]]}」和「{labels[field]}」，请选不同的列"
                )
            used[column] = field
        return self


class ImportDefaultsIn(BaseModel):
    """整批默认值：某一列缺失时统一填，界面上会显示受影响的行数。"""

    direction: Literal["", "expense", "income", "refund", "transfer"] = ""
    status: Literal["", "success", "pending", "failed", "closed"] = ""
    category: str = ""

    @field_validator("category")
    @classmethod
    def _cat(cls, value: str) -> str:
        text = (value or "").strip()
        if text and text not in CATEGORIES:
            raise ValueError("请选择一个已有的消费分类")
        return text


class ImportPreviewIn(BaseModel):
    file_id: str = Field(min_length=4, max_length=40)
    sheet: str = Field(min_length=1, max_length=80)
    header_row: int = Field(ge=1, le=200)
    # 平台决定「不计收支」「/」这类写法怎么解释，前端会传过来
    platform: str = Field(default="", max_length=16)
    mapping: ImportMappingIn = Field(default_factory=ImportMappingIn)
    defaults: ImportDefaultsIn = Field(default_factory=ImportDefaultsIn)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=300)

    @field_validator("sheet")
    @classmethod
    def _trim_sheet(cls, value: str) -> str:
        return value.strip()


class ImportColumnsIn(BaseModel):
    """只问「这一行当表头的话，列名和样例长什么样」（用户手改表头行时用）。"""

    file_id: str = Field(min_length=4, max_length=40)
    sheet: str = Field(min_length=1, max_length=80)
    header_row: int = Field(ge=1, le=200)

    @field_validator("sheet")
    @classmethod
    def _trim_sheet(cls, value: str) -> str:
        return value.strip()

# ---------------------------------------------------------------- 阶段 2B：确认导入

IMPORT_PLATFORMS = ("alipay", "wechat", "other", "unknown")

# 一次最多传几张截图（和 config.MAX_SCREENSHOTS_PER_BATCH 保持同一个口径）
MAX_SHOTS = 5


class ImportRowEditIn(BaseModel):
    """用户在某一行上改过的内容。

    金额收的是**用户输入的元**（字符串），后端再自己解析成整数分——
    前端算出来的分和问题列表都不采信，只把它当"用户输入"重新校验。
    """

    row_no: int = Field(ge=1, le=100000)
    trade_date: str | None = Field(default=None, max_length=32)
    trade_time: str | None = Field(default=None, max_length=16)
    amount_text: str | None = Field(default=None, max_length=32)
    direction: str | None = Field(default=None, max_length=16)
    status: str | None = Field(default=None, max_length=16)
    merchant: str | None = Field(default=None, max_length=60)
    product: str | None = Field(default=None, max_length=80)
    nature: str | None = Field(default=None, max_length=16)
    category: str | None = Field(default=None, max_length=20)
    note: str | None = Field(default=None, max_length=120)
    external_id: str | None = Field(default=None, max_length=64)

    @field_validator("nature")
    @classmethod
    def _check_nature(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if text not in NATURES:
            raise ValueError("交易性质只能选：消费 / 转账 / 红包 / 退款 / 充值 / 提现 / 账户内部流转 / 其他")
        return text


class ImportOwnershipIn(BaseModel):
    """用户对某一行的余额归属决定：1 = 已含在余额里（不扣），0 = 余额之后的新支出（要扣）。"""

    row_no: int = Field(ge=1, le=100000)
    excluded: int = Field(ge=0, le=1)


class ImportCheckIn(BaseModel):
    file_id: str = Field(min_length=4, max_length=40)
    sheet: str = Field(min_length=1, max_length=80)
    header_row: int = Field(ge=1, le=200)
    platform: str = Field(default="unknown", max_length=16)
    mapping: ImportMappingIn = Field(default_factory=ImportMappingIn)
    defaults: ImportDefaultsIn = Field(default_factory=ImportDefaultsIn)
    edits: list[ImportRowEditIn] = Field(default_factory=list, max_length=3000)
    # 本次不导入的行（重复/冲突默认在里面，用户也可以手动排除正常行）
    excluded_rows: list[int] = Field(default_factory=list, max_length=10000)
    # 用户明确要"还是要导入"的重复/冲突行
    include_rows: list[int] = Field(default_factory=list, max_length=10000)
    # 余额口径归属的人工决定
    ownership: list[ImportOwnershipIn] = Field(default_factory=list, max_length=3000)

    @field_validator("sheet")
    @classmethod
    def _trim_sheet(cls, value: str) -> str:
        return value.strip()

    @field_validator("platform")
    @classmethod
    def _check_platform(cls, value: str) -> str:
        text = (value or "").strip()
        if text not in IMPORT_PLATFORMS:
            raise ValueError(f"账单来源只能是：{'、'.join(IMPORT_PLATFORMS)}")
        return text


class ImportCommitIn(BaseModel):
    check_id: int = Field(ge=1)
    client_request_id: str = Field(min_length=8, max_length=64)


class BulkCategoryIn(BaseModel):
    """批量改分类/性质：导入后一堆「其他」的时候用。

    分类和性质至少给一个；只改性质时不去动用户已经选好的分类。
    """

    ids: list[int] = Field(min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=20)
    nature: str | None = Field(default=None, max_length=20)

    @field_validator("category")
    @classmethod
    def _check_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from .categories import is_category

        text = (value or "").strip()
        if not is_category(text):
            raise ValueError("请选一个现有的消费分类")
        return text

    @field_validator("nature")
    @classmethod
    def _check_nature(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = (value or "").strip()
        if text not in NATURES:
            raise ValueError("交易性质只能是：" + "、".join(NATURES))
        return text

    @model_validator(mode="after")
    def _require_one(self):
        if not self.category and not self.nature:
            raise ValueError("要么改分类，要么改性质，两个都空就没东西可改了")
        return self

# ---------------------------------------------------------------------------
# 阶段 3A：账号、邀请码、删除账号
# ---------------------------------------------------------------------------


class RegisterIn(BaseModel):
    username: str = Field(min_length=2, max_length=32, description='用户名')
    password: str = Field(min_length=8, max_length=200, description='密码')
    invite_code: str = Field(min_length=4, max_length=64, description='邀请码')

    @field_validator('username')
    @classmethod
    def _clean_username(cls, value: str) -> str:
        name = (value or '').strip()
        if not all(ch.isalnum() or ch in '_-' for ch in name):
            raise ValueError('用户名只能用字母、数字、下划线和短横线')
        return name


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class InviteCreateIn(BaseModel):
    max_uses: int = Field(default=1, ge=1, le=500)
    valid_days: int | None = Field(default=7, ge=1, le=365)
    note: str = Field(default='', max_length=120)


class AccountDeleteIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    # 必须手动输入「删除」两个字，防止手滑
    confirm_text: str = Field(min_length=1, max_length=16)

    @field_validator('confirm_text')
    @classmethod
    def _check_confirm(cls, value: str) -> str:
        if (value or '').strip() != '删除':
            raise ValueError('请在确认框里输入「删除」两个字')
        return '删除'

# ---------------------------------------------------------------------------
# 阶段 3B：AI 建议与人设
# ---------------------------------------------------------------------------


class AiPreferencesIn(BaseModel):
    """用户自己的 AI 偏好：选哪个人设、同不同意把必要数据发给模型服务商。"""

    persona_id: int | None = Field(default=None, ge=1)
    consent: bool | None = None


class AiAnalyzeIn(BaseModel):
    kind: Literal["consumption", "budget"]
    start: str | None = Field(default=None, max_length=10)
    end: str | None = Field(default=None, max_length=10)
    request_key: str = Field(min_length=8, max_length=64)

    @field_validator("start", "end")
    @classmethod
    def _dates(cls, value: str | None) -> str | None:
        return _check_date(value, "日期") if value else None

    @model_validator(mode="after")
    def _range(self) -> "AiAnalyzeIn":
        if self.start and self.end and self.start > self.end:
            raise ValueError("开始日期不能晚于结束日期")
        return self


class AiPurchaseIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    price_cents: int = Field(gt=0, le=MAX_CENTS)
    category: str
    purpose: str = Field(default="", max_length=200)
    urgency: Literal["", "low", "medium", "high"] = ""
    has_alternative: bool = False
    planned_date: str | None = Field(default=None, max_length=10)
    request_key: str = Field(min_length=8, max_length=64)

    @field_validator("category")
    @classmethod
    def _category(cls, value: str) -> str:
        if value not in CATEGORIES:
            raise ValueError("这个分类不在允许的范围里")
        return value

    @field_validator("planned_date")
    @classmethod
    def _planned(cls, value: str | None) -> str | None:
        return _check_date(value, "预计购买日期") if value else None


class AiClassifyIn(BaseModel):
    tx_ids: list[int] = Field(min_length=1, max_length=50)
    request_key: str = Field(min_length=8, max_length=64)


class AiReviewIn(BaseModel):
    """已分类账单的 AI 复核：和「猜分类」是两个独立入口，不能合成一个。"""

    tx_ids: list[int] = Field(min_length=1, max_length=50)
    request_key: str = Field(min_length=8, max_length=64)


class MemoryPatchIn(BaseModel):
    """改一条分类记忆的分类。键（商户/商品）不允许改，只能改分类。"""

    category: str

    @field_validator("category")
    @classmethod
    def _cat(cls, value: str) -> str:
        from .categories import is_category

        if not is_category(value):
            raise ValueError("分类只能是：" + "、".join(CATEGORIES))
        return value


class PersonaIn(BaseModel):
    """管理员创建人设。提示词只存在服务端，普通用户接口不返回。"""

    name: str = Field(min_length=1, max_length=40)
    summary: str = Field(default="", max_length=200)
    prompt: str = Field(default="", max_length=4000)
    is_active: bool = True
    is_default: bool = False
    sort_order: int = Field(default=100, ge=0, le=9999)

    @field_validator("name", "summary", "prompt")
    @classmethod
    def _strip(cls, value: str) -> str:
        return (value or "").strip()


class PersonaPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    summary: str | None = Field(default=None, max_length=200)
    prompt: str | None = Field(default=None, max_length=4000)
    is_active: bool | None = None
    is_default: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=9999)


# ---------------------------------------------------------------------------
# 阶段 4：消费截图识别
# ---------------------------------------------------------------------------


class ImageRecognizeIn(BaseModel):
    """识别请求：用户可以先选平台，也可以留空让模型自己判断。

    平台留空时是"请模型看看这是哪个平台"，不是"默认支付宝"——
    认不出来就必须回到「无法确认，请选择」，不能悄悄按支付宝记账。
    """

    image_ids: list[str] = Field(min_length=1, max_length=MAX_SHOTS)
    platform: str = Field(default="", max_length=16)
    request_key: str = Field(min_length=8, max_length=64)

    @field_validator("platform")
    @classmethod
    def _platform(cls, value: str) -> str:
        text = (value or "").strip()
        if text and text not in IMPORT_PLATFORMS:
            raise ValueError("平台只能是：" + "、".join(IMPORT_PLATFORMS))
        return text


class ImageDiscardIn(BaseModel):
    """丢弃哪些截图；不给 id 就当作"一张都不要了"。"""

    image_ids: list[str] = Field(default_factory=list, max_length=MAX_SHOTS)


class ImageConsentIn(BaseModel):
    """图片发送同意。

    这是**独立的**一次同意：文本 AI 那套「只发汇总数字」的同意不能顶替它，
    因为截图识别会把原始图片发给视觉模型服务商。
    """

    agree: bool


class ImageCheckIn(BaseModel):
    """把识别结果送进现有的检查流程（去重、余额归属、预算影响都在那一步算）。"""

    preview_id: str = Field(min_length=4, max_length=64)
    platform: str = Field(default="unknown", max_length=16)
    edits: list[ImportRowEditIn] = Field(default_factory=list, max_length=3000)
    excluded_rows: list[int] = Field(default_factory=list, max_length=10000)
    include_rows: list[int] = Field(default_factory=list, max_length=10000)
    ownership: list[ImportOwnershipIn] = Field(default_factory=list, max_length=3000)

    @field_validator("platform")
    @classmethod
    def _platform(cls, value: str) -> str:
        text = (value or "").strip()
        if text not in IMPORT_PLATFORMS:
            raise ValueError("平台只能是：" + "、".join(IMPORT_PLATFORMS))
        return text

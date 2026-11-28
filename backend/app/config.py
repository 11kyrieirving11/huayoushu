"""运行配置：运行环境、路径、数据库位置、模型服务参数。

阶段 0（试用环境与数据安全准备）之后，这里多了一个概念：**运行环境**。

    development  本机个人使用（默认），数据库 data/huayoushu.db
    test         自动化测试，数据库必须在 tmp/test_data/ 下，绝不允许连正式库
    trial        给组员试用，数据库 data/trial/huayoushu_trial.db

原则：
1. 密钥只从后端环境变量（backend/.env 或系统环境变量）读取，绝不写入前端。
2. 文本模型与图片模型分别配置，不假设同一个密钥既能聊天又能看图。
3. 未配置时不做任何"假装成功"的降级。
4. 环境名、数据库路径、上传目录、备份目录在启动时必须能被打印出来——
   用的人要随时知道自己连的是哪个库。
5. 路径有问题（非法环境、试用环境指向正式库、目录不可写）时**直接报错并停止启动**，
   不允许悄悄退回默认的正式数据库。
"""

from __future__ import annotations

import ipaddress
import os
import tempfile
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent

# backend/.env 优先；不存在时只用系统环境变量。
# 注意：.env 只放本机，已在 .gitignore 里忽略，不要提交。
load_dotenv(BACKEND_DIR / ".env")


class ConfigError(ValueError):
    """配置有问题，必须停止启动（不要降级到正式数据库）。"""


ENV_NAMES = ("development", "test", "trial")
ENV_LABELS = {
    "development": "开发 / 本机个人使用",
    "test": "自动化测试（临时数据库）",
    "trial": "试用（给组员用）",
}

# 正式/个人数据库：只允许 development 环境使用，其他环境指向它直接报错。
PRODUCTION_DB_PATH = PROJECT_ROOT / "data" / "huayoushu.db"
# 试用库固定放在 data/trial/ 下（文档与代码以这里的判断为准）。
TRIAL_DB_ROOT = PROJECT_ROOT / "data" / "trial"
# 测试库必须落在项目 tmp 目录下，防止测试误连真实数据。
TEST_DB_ROOT = PROJECT_ROOT / "tmp"
# 测试库的默认文件：即使试用环境把库放进 tmp，也不能正好用这个。
TEST_DB_PATH = TEST_DB_ROOT / "test_data" / "huayoushu_test.db"
# 「演练」目标根目录：只允许往这里写一次性的库（恢复演练、临时验证）。
# tmp/ 与系统临时目录都算；正式库永远不在其中。
REHEARSAL_ROOT = TEST_DB_ROOT


def _abs_path(raw: str | None, default: Path) -> Path:
    text = (raw or "").strip()
    if not text:
        return default
    path = Path(text)
    return path if path.is_absolute() else (PROJECT_ROOT / path)


def _read_env_name() -> str:
    """读 HUAYOUSHU_ENV。写错就保留原样，交给 validate() 报错，而不是偷偷改成 development。"""
    raw = (os.getenv("HUAYOUSHU_ENV") or "").strip()
    return raw.lower() if raw else "development"


ENV = _read_env_name()


def _env_defaults(name: str) -> tuple[Path, Path, Path]:
    """(数据库, 上传目录, 备份目录) 的默认值。"""
    if name == "test":
        base = TEST_DB_ROOT / "test_data"
        return base / "huayoushu_test.db", base / "uploads", base / "backups"
    if name == "trial":
        base = PROJECT_ROOT / "data" / "trial"
        return base / "huayoushu_trial.db", base / "uploads", PROJECT_ROOT / "backups" / "trial"
    return (
        PRODUCTION_DB_PATH,
        PROJECT_ROOT / "data" / "uploads",
        PROJECT_ROOT / "backups" / "development",
    )


_DEFAULT_DB, _DEFAULT_UPLOADS, _DEFAULT_BACKUPS = _env_defaults(ENV)

# --- 环境变量优先级 -------------------------------------------------------
# 新变量：HUAYOUSHU_DB_PATH / HUAYOUSHU_UPLOAD_DIR / HUAYOUSHU_BACKUP_DIR
# 旧变量：APP_DB_PATH / APP_DATA_DIR（第一阶段就在用，保留兼容，不再新增使用）
_LEGACY_DATA_DIR = (os.getenv("APP_DATA_DIR") or "").strip()


def _pick_db_path() -> tuple[Path, str]:
    new = (os.getenv("HUAYOUSHU_DB_PATH") or "").strip()
    if new:
        return _abs_path(new, _DEFAULT_DB), "HUAYOUSHU_DB_PATH"
    legacy = (os.getenv("APP_DB_PATH") or "").strip()
    if legacy:
        return _abs_path(legacy, _DEFAULT_DB), "APP_DB_PATH（旧变量，建议改成 HUAYOUSHU_DB_PATH）"
    if _LEGACY_DATA_DIR:
        return (
            _abs_path(_LEGACY_DATA_DIR, _DEFAULT_DB.parent) / "huayoushu.db",
            "APP_DATA_DIR（旧变量，建议改成 HUAYOUSHU_DB_PATH）",
        )
    return _DEFAULT_DB, "环境默认值"


def _pick_dir(var_name: str, default: Path) -> tuple[Path, str]:
    raw = (os.getenv(var_name) or "").strip()
    if raw:
        return _abs_path(raw, default), var_name
    if default == _DEFAULT_UPLOADS and _LEGACY_DATA_DIR:
        return _abs_path(_LEGACY_DATA_DIR, default.parent) / "uploads", "APP_DATA_DIR（旧变量）"
    return default, "环境默认值"


DB_PATH, DB_PATH_SOURCE = _pick_db_path()
UPLOAD_DIR, UPLOAD_DIR_SOURCE = _pick_dir("HUAYOUSHU_UPLOAD_DIR", _DEFAULT_UPLOADS)
BACKUP_DIR, BACKUP_DIR_SOURCE = _pick_dir("HUAYOUSHU_BACKUP_DIR", _DEFAULT_BACKUPS)

# 兼容旧代码：data 目录就是数据库所在目录
DATA_DIR = DB_PATH.parent

APP_NAME = "花有数"
APP_VERSION = "0.9.2-stage4"

# --- 文本模型（消费解释、预算分配建议、购买建议）---
TEXT_AI_BASE_URL = os.getenv("TEXT_AI_BASE_URL", "").strip()
TEXT_AI_MODEL = os.getenv("TEXT_AI_MODEL", "").strip()
TEXT_AI_API_KEY = os.getenv("TEXT_AI_API_KEY", "").strip()
TEXT_AI_TIMEOUT = float(os.getenv("TEXT_AI_TIMEOUT_SECONDS", "30") or 30)

# --- 图片模型（截图识别）---
VISION_AI_BASE_URL = os.getenv("VISION_AI_BASE_URL", "").strip()
VISION_AI_MODEL = os.getenv("VISION_AI_MODEL", "").strip()
VISION_AI_API_KEY = os.getenv("VISION_AI_API_KEY", "").strip()
VISION_AI_TIMEOUT = float(os.getenv("VISION_AI_TIMEOUT_SECONDS", "60") or 60)

# 费用闸门：每天最多调用多少次模型（防止无限付费重试）
# 额度分两层：AI_DAILY_CALL_LIMIT 是**全服务**每日上限（所有用户加起来），
# AI_USER_DAILY_LIMIT 是**单用户**每日上限。两者都按"成功或失败的一次真实调用"计数，
# 缓存命中不计。清空账单数据**不会**重置额度（调用记录不属于账单）。
AI_DAILY_CALL_LIMIT = int(os.getenv("AI_DAILY_CALL_LIMIT", "50") or 50)
AI_USER_DAILY_LIMIT = int(os.getenv("AI_USER_DAILY_LIMIT", "20") or 20)
# 同一用户同时进行中的调用上限（防止连点导致并发重复调用）
AI_USER_CONCURRENCY_LIMIT = int(os.getenv("AI_USER_CONCURRENCY_LIMIT", "1") or 1)
# 单次调用的输入字符上限与输出 token 上限
AI_MAX_INPUT_CHARS = int(os.getenv("AI_MAX_INPUT_CHARS", "6000") or 6000)
AI_MAX_OUTPUT_TOKENS = int(os.getenv("AI_MAX_OUTPUT_TOKENS", "700") or 700)
# 建议结果缓存时长（数据或人设变化后自动失效）
AI_CACHE_TTL_MINUTES = int(os.getenv("AI_CACHE_TTL_MINUTES", "30") or 30)
# 用户同意的条款版本：改了发送字段范围就换版本，用户需要重新同意
AI_CONSENT_VERSION = os.getenv("AI_CONSENT_VERSION", "2026-10-27").strip() or "2026-10-27"
# 单次分类建议最多允许提交多少笔交易
AI_CLASSIFY_BATCH_LIMIT = int(os.getenv("AI_CLASSIFY_BATCH_LIMIT", "20") or 20)
# 图片识别的同意版本：原始截图会发给视觉模型服务商，和文字同意分开、单独换版本。
AI_SCREENSHOT_CONSENT_VERSION = (
    os.getenv("AI_SCREENSHOT_CONSENT_VERSION", "2026-10-28").strip() or "2026-10-28"
)

# 上传限制（阶段 2 使用）
MAX_XLSX_BYTES = int(os.getenv("MAX_XLSX_BYTES", str(5 * 1024 * 1024)) or 5 * 1024 * 1024)
MAX_IMAGE_BYTES = int(os.getenv("MAX_IMAGE_BYTES", str(8 * 1024 * 1024)) or 8 * 1024 * 1024)

# 截图识别（阶段 4）
# 一次最多几张截图：太多会让一次识别既慢又贵，也让核对变得难做。
MAX_SCREENSHOTS_PER_BATCH = int(os.getenv("MAX_SCREENSHOTS_PER_BATCH", "5") or 5)
# 图片识别的每日额度（按用户+按服务两层，含义和文本模型一致）
VISION_DAILY_LIMIT = int(os.getenv("VISION_DAILY_LIMIT", "20") or 20)
# 整个服务（所有用户加起来）每天最多识别多少张图：防止一个人把额度用光或者账单失控。
# 注意：这是"张"数，不是"次"数——一次请求可以包含多张图，每张都算一次调用。
VISION_SERVICE_DAILY_LIMIT = int(
    os.getenv("VISION_SERVICE_DAILY_LIMIT", str(VISION_DAILY_LIMIT * 10)) or VISION_DAILY_LIMIT * 10
)
# 原始截图在待处理目录里最多留多久（分钟）；过期由清理函数按文件时间删掉
SCREENSHOT_TTL_MINUTES = int(os.getenv("SCREENSHOT_TTL_MINUTES", "30") or 30)
# 识别成功后是否把原图挪到 processed 目录保留；默认 0 = 直接删掉（隐私优先）
SCREENSHOT_KEEP_PROCESSED = os.getenv("SCREENSHOT_KEEP_PROCESSED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# 截图临时文件的根目录（在 UPLOAD_DIR 下面，按用户分子目录）
SCREENSHOT_DIR_NAME = "screenshots"


def screenshot_root() -> Path:
    """截图临时目录。每次调用都算一遍，方便测试时改 UPLOAD_DIR。"""
    return UPLOAD_DIR / SCREENSHOT_DIR_NAME


# 上传文件的三个子目录：(待处理, 已入账, 处理失败)
UPLOAD_SUBDIRS = ("pending", "processed", "failed")

# 明显是占位符的值，启动时只告警，不阻断（真正调用模型前还会再校验一次）
_PLACEHOLDER_HINTS = ("your-key", "your_key", "xxx", "sk-xxx", "changeme", "填写", "请填")


def _mask(key: str) -> str:
    """只暴露密钥长度与首尾，避免日志/接口泄露完整密钥。"""
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:3]}{'*' * 8}{key[-2:]}"


def text_ai_configured() -> bool:
    return bool(TEXT_AI_BASE_URL and TEXT_AI_MODEL and TEXT_AI_API_KEY)


def text_ai_endpoint() -> str:
    """把 TEXT_AI_BASE_URL 拼成 chat/completions 的完整地址（只有这里拼）。

    支持三种写法，结果都一样：
      https://api.deepseek.com            -> https://api.deepseek.com/v1/chat/completions
      https://api.deepseek.com/v1         -> https://api.deepseek.com/v1/chat/completions
      https://api.deepseek.com/v1/chat/completions -> 原样使用
    """
    base = (TEXT_AI_BASE_URL or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def vision_ai_configured() -> bool:
    return bool(VISION_AI_BASE_URL and VISION_AI_MODEL and VISION_AI_API_KEY)


def _looks_like_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    if not lowered:
        return False
    return any(hint in lowered for hint in _PLACEHOLDER_HINTS)


def _is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


# --- 路径安全校验：配置里的默认路径与命令行 --db 共用同一套规则 -------------
DB_KINDS = {
    "production": "个人正式库",
    "trial": "试用库",
    "rehearsal": "临时演练库",
    "other": "其它位置",
}


def resolve_target(raw: str | Path, default: Path | None = None) -> Path:
    """把路径变成规范化的绝对路径。

    - 相对路径按项目约定（项目根目录）解析，而不是按"当前命令行在哪个目录"。
    - 解析 `..` 与符号链接后再比较，避免用 `..\\..\\data` 或链接绕过检查。
    - 目标还不存在时也能算（用 resolve(strict=False)），不要求文件已经存在。
    """
    if isinstance(raw, Path):
        path = raw if raw.is_absolute() else (PROJECT_ROOT / raw)
    else:
        text = (raw or "").strip()
        if not text:
            if default is None:
                raise ConfigError("数据库路径是空的。请填一个路径，或删掉这个参数用环境默认值。")
            return default.resolve()
        path = Path(text)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
    try:
        return path.resolve(strict=False)
    except OSError:  # pragma: no cover - 极端情况（盘符失效等）
        return path.absolute()


def _in_system_temp(path: Path) -> bool:
    """系统临时目录也算"演练位置"（测试里用 tmp_path 就是这种情况）。"""
    candidates: list[Path] = []
    for name in ("TEMP", "TMP"):
        value = os.getenv(name)
        if value:
            candidates.append(Path(value))
    try:
        candidates.append(Path(tempfile.gettempdir()))
    except OSError:  # pragma: no cover
        pass
    for root in candidates:
        try:
            resolved_root = root.resolve()
        except OSError:  # pragma: no cover
            continue
        if path == resolved_root or _is_inside(path, resolved_root):
            return True
    return False


def classify_db_path(raw: str | Path) -> tuple[Path, str]:
    """判断一个数据库路径属于谁：production / trial / rehearsal / other。"""
    path = resolve_target(raw)
    if path == PRODUCTION_DB_PATH.resolve():
        return path, "production"
    if _is_inside(path, TRIAL_DB_ROOT):
        return path, "trial"
    if _is_inside(path, REHEARSAL_ROOT) or _in_system_temp(path):
        return path, "rehearsal"
    return path, "other"


def check_db_path(
    raw: str | Path,
    *,
    env: str | None = None,
    purpose: str = "操作",
    allow_production: bool = True,
) -> dict[str, str]:
    """校验"这次真正要操作的数据库路径"，不符合环境规则就抛 ConfigError。

    规则（与 docs/阶段0环境与数据安全说明.md 一致）：
    - development：只允许个人正式库 data/huayoushu.db，或 tmp/ 与系统临时目录里的演练库
      （tmp/restore_demo/ 这种）；不允许试用库（data/trial/），不允许测试环境的默认库
      （tmp/test_data/huayoushu_test.db），也不允许 data/custom.db 这类没列入规则的
      自定义位置——想放别处请先改设计文档，再改这里的规则。
    - trial：只允许 data/trial/ 下（或 tmp/ 与系统临时目录里的演练库）；
      绝不允许个人正式库，也不允许借用测试环境的默认库或测试数据目录。
    - test：只允许 tmp/ 下（含系统临时目录）；不允许 data/ 下任何库。
    """
    env_name = (env if env is not None else ENV).strip().lower()
    if env_name not in ENV_NAMES:
        raise ConfigError(
            f"HUAYOUSHU_ENV 只能是 {' / '.join(ENV_NAMES)} 之一，当前是「{env_name}」。"
        )

    path, kind = classify_db_path(raw)
    if path.suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
        raise ConfigError(f"数据库路径看起来不是数据库文件：{path}（应当以 .db 结尾）。")

    if kind == "production":
        if env_name != "development":
            raise ConfigError(
                f"{purpose}被拒绝：当前环境是「{env_name}」，但目标数据库是个人正式库：{path}。\n"
                f"{ENV_LABELS.get(env_name, env_name)}不能用个人正式数据库，"
                "测试和试用环境都不得读写、迁移、备份或恢复正式库——"
                "即使加上 --confirm-production 也不会绕过这条限制。\n"
                "如果你只是想演练恢复流程，请把 --db 改成 tmp/ 下的临时文件。"
            )
        if not allow_production:
            raise ConfigError(
                f"{purpose}被拒绝：目标是个人正式库：{path}。\n"
                "确需操作正式库，请在 development 环境下加 --confirm-production 再执行。"
            )
    elif kind == "trial":
        if env_name == "test":
            raise ConfigError(
                f"{purpose}被拒绝：{path} 是试用库（data/trial 下），测试环境只能用 tmp/ 里的库。"
            )
        if env_name == "development":
            raise ConfigError(
                f"{purpose}被拒绝：{path} 是试用库（data/trial 下）。"
                "开发环境请用 data/huayoushu.db，或把目标放到 tmp/ 里做演练。"
            )
    elif kind == "rehearsal":
        # 测试环境的默认库与它所在的数据目录，只归 test 环境使用。
        # 这里必须按"规范化后的实际路径"判断：tmp\test_data\..\test_data\x.db 也会被解成同一处。
        if env_name != "test":
            if path == TEST_DB_PATH.resolve() or _is_inside(path, TEST_DB_PATH.parent):
                raise ConfigError(
                    f"{purpose}被拒绝：{path} 属于测试环境的默认数据库位置（{TEST_DB_PATH.parent}）。\n"
                    "开发和试用环境都不能借用它，否则两边的数据会互相覆盖。\n"
                    "只想演练恢复流程的话，把 --db 改成 tmp/restore_demo/ 这类自己的临时目录。"
                )
    else:  # other：项目目录下但不属于任何环境的自定义位置
        if env_name == "test":
            raise ConfigError(
                f"{purpose}被拒绝：测试环境的数据库不能放在 data 下，也不能随便找别的位置：{path}。\n"
                f"请放到 {TEST_DB_ROOT}（或系统临时目录）里，测试永远不该写真实数据。"
            )
        if env_name == "trial":
            raise ConfigError(
                f"{purpose}被拒绝：{path} 不在允许的位置。\n"
                "试用库必须放在 data/trial/ 下（默认 data/trial/huayoushu_trial.db）；"
                "只想演练的话，把目标放到 tmp/ 里。"
            )
        if env_name == "development":
            raise ConfigError(
                f"{purpose}被拒绝：{path} 不在开发环境允许的位置。\n"
                f"开发环境只能用个人正式库 {PRODUCTION_DB_PATH}，"
                "或 tmp/ 与系统临时目录里的演练库（例如 tmp/restore_demo/）。\n"
                "data/ 下的其它自定义库（如 data/custom.db）会让人分不清哪份才是真实数据，"
                "所以先修设计文档与这里的规则，再加新的位置。"
            )

    return {
        "path": str(path),
        "kind": kind,
        "kind_label": DB_KINDS.get(kind, kind),
        "env": env_name,
    }


def ensure_dirs() -> list[str]:
    """建目录（数据库目录、上传目录及其子目录、备份目录）。失败抛出 ConfigError。"""
    created: list[str] = []
    for label, path in (
        ("数据库目录", DB_PATH.parent),
        ("上传目录", UPLOAD_DIR),
        ("备份目录", BACKUP_DIR),
    ):
        try:
            if not path.exists():
                path.mkdir(parents=True, exist_ok=True)
                created.append(str(path))
        except OSError as exc:
            raise ConfigError(f"{label}建不出来：{path}（{exc}）。请检查路径和权限。") from exc
    for name in UPLOAD_SUBDIRS:
        sub = UPLOAD_DIR / name
        try:
            if not sub.exists():
                sub.mkdir(parents=True, exist_ok=True)
                created.append(str(sub))
        except OSError as exc:
            raise ConfigError(f"上传子目录建不出来：{sub}（{exc}）。") from exc
    return created


def _check_writable(path: Path, label: str) -> None:
    probe = path / ".write_check"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ConfigError(f"{label}不可写：{path}（{exc}）。请检查目录权限。") from exc


def validate_paths(check_writable: bool = True) -> list[str]:
    """启动前检查。返回告警列表；致命问题抛 ConfigError（调用方必须停止启动）。"""
    warnings: list[str] = []

    if ENV not in ENV_NAMES:
        raise ConfigError(
            "HUAYOUSHU_ENV 只能是 development / test / trial 之一，"
            f"当前是「{ENV}」。不改的话程序不知道该用哪个数据库，所以直接停止。"
        )

    if not str(DB_PATH).strip():
        raise ConfigError("数据库路径是空的。请设置 HUAYOUSHU_DB_PATH，或删掉它让程序用环境默认值。")

    # 配置里的库路径与命令行 --db 走同一套规则（check_db_path）。
    # 这里用 DB_PATH 的实际规范化路径判断，不再只看环境名。
    checked = check_db_path(
        DB_PATH,
        env=ENV,
        purpose="启动数据库",
        allow_production=(ENV == "development"),
    )
    db_file = Path(checked["path"])

    if _is_inside(UPLOAD_DIR, PROJECT_ROOT / "frontend"):
        raise ConfigError(
            f"上传目录不能放在前端目录里：{UPLOAD_DIR}。"
            "上传的账单不能通过网页静态路径被直接访问。"
        )

    ensure_dirs()
    if check_writable:
        _check_writable(UPLOAD_DIR, "上传目录")
        _check_writable(BACKUP_DIR, "备份目录")

    if ENV == "development" and _is_inside(db_file, TEST_DB_ROOT):
        warnings.append(f"当前是开发环境，但数据库指向 tmp 下的测试库：{db_file}")

    for label, value in (
        ("TEXT_AI_API_KEY", TEXT_AI_API_KEY),
        ("VISION_AI_API_KEY", VISION_AI_API_KEY),
    ):
        if _looks_like_placeholder(value):
            warnings.append(f"{label} 看起来还是占位符（例如 your-key / xxx），真正调用模型前请换成真密钥。")

    if ENV == "trial":
        try:
            bind = resolve_bind()
        except ConfigError:
            raise
        if bind["remote_mode"] == "tailscale":
            warnings.append(
                "当前是私人网络试用模式（Tailscale）：只有加入同一条 Tailscale 网络、"
                "并且拿到邀请码注册过账号的人才能访问。不要用 Funnel，也不要把链接转发给网络之外的人。"
            )
        else:
            warnings.append(
                "试用环境已经要求登录（邀请制账号），但私人网络访问还没开启：服务只监听 127.0.0.1，"
                "别的设备连不上。要让组员访问请设 HUAYOUSHU_REMOTE_MODE=tailscale 并用 Tailscale Serve。"
            )

    return warnings


# --- 阶段 3C：监听地址与私人网络（Tailscale）访问 ------------------------------
# 设计原则：**默认永远只监听本机回环**。要让别的设备访问，必须同时满足
#   1) HUAYOUSHU_ENV=trial（development 永远只能是本机）
#   2) HUAYOUSHU_REMOTE_MODE=tailscale（显式开启）
#   3) 要么用 Tailscale Serve 转发到 127.0.0.1（推荐），要么把 BIND_HOST 设成
#      本机的 Tailscale 地址（100.64.0.0/10 或 fd7a:115c:a1e0::/48）
# 任何一条不满足都不允许远程监听，宁可直接报错，也不偷偷开放。
REMOTE_MODES = ("off", "tailscale")
REMOTE_MODE_LABELS = {
    "off": "关闭（仅本机）",
    "tailscale": "开启（仅 Tailscale 私人网络）",
}
TAILSCALE_MODES = ("serve", "bind")
TAILSCALE_MODE_LABELS = {
    "serve": "Tailscale Serve 转发（应用仍只听 127.0.0.1）",
    "bind": "直接监听本机 Tailscale 地址",
}
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_BIND_PORT = 8000
# Tailscale 用的地址段（CGNAT 100.64.0.0/10 与 Tailscale 的 IPv6 ULA 前缀）
TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
# 常见的"想当然"绑定地址：这些一律拒绝，因为它们等于把端口暴露到所有网卡
WILDCARD_HOSTS = ("0.0.0.0", "::", "*", "")


def _env_text(name: str, default: str = "") -> str:
    return (os.getenv(name) or "").strip() or default


REMOTE_MODE = _env_text("HUAYOUSHU_REMOTE_MODE", "off").lower()
TAILSCALE_MODE = _env_text("HUAYOUSHU_TAILSCALE_MODE", "serve").lower()
BIND_HOST = _env_text("HUAYOUSHU_BIND_HOST", DEFAULT_BIND_HOST).lower()
# 允许外部访问时用的主机名（Tailscale 的机器名，例如 my-pc.tailnet-xxxx.ts.net）。
# 只用于 Host 头校验，不参与绑定；留空表示"没配置，按 *.ts.net + 回环放行"。
PUBLIC_HOST = _env_text("HUAYOUSHU_PUBLIC_HOST").lower().rstrip(".")


def _read_bind_port() -> int:
    """端口写错时保留一个安全默认值，真正的报错交给 resolve_bind()。"""
    raw = _env_text("HUAYOUSHU_BIND_PORT")
    if not raw:
        return DEFAULT_BIND_PORT
    try:
        return int(raw)
    except ValueError:
        return -1


BIND_PORT = _read_bind_port()


def _is_loopback(host: str) -> bool:
    return host.strip().lower() in LOOPBACK_HOSTS


def _tailnet_address(host: str) -> str | None:
    """如果是 Tailscale 地址就返回 "ipv4"/"ipv6"，否则 None。"""
    try:
        ip = ipaddress.ip_address(host.strip())
    except ValueError:
        return None
    if ip.version == 4 and ip in TAILNET_V4:
        return "ipv4"
    if ip.version == 6 and ip in TAILNET_V6:
        return "ipv6"
    return None


def resolve_bind(
    *,
    env: str | None = None,
    host: str | None = None,
    port: int | None = None,
    remote: str | None = None,
    tailscale_mode: str | None = None,
) -> dict[str, object]:
    """校验并解释"这次要监听在哪"。不合规抛 ConfigError（调用方必须停止启动）。

    返回的字典给启动日志、脚本和测试用；**不含任何路径与密钥**。
    """
    env_name = (env if env is not None else ENV).strip().lower()
    if env_name not in ENV_NAMES:
        raise ConfigError(
            f"HUAYOUSHU_ENV 只能是 {' / '.join(ENV_NAMES)} 之一，当前是「{env_name}」。"
        )

    remote_mode = (remote if remote is not None else REMOTE_MODE).strip().lower()
    if remote_mode not in REMOTE_MODES:
        raise ConfigError(
            f"HUAYOUSHU_REMOTE_MODE 只能是 {' / '.join(REMOTE_MODES)} 之一，"
            f"当前是「{remote_mode}」。留空或写 off 表示只允许本机访问。"
        )

    ts_mode = (tailscale_mode if tailscale_mode is not None else TAILSCALE_MODE).strip().lower()
    if ts_mode not in TAILSCALE_MODES:
        raise ConfigError(
            f"HUAYOUSHU_TAILSCALE_MODE 只能是 {' / '.join(TAILSCALE_MODES)} 之一，"
            f"当前是「{ts_mode}」。通常不用改，默认 serve。"
        )

    bind_host = (host if host is not None else BIND_HOST).strip().lower()
    raw_port = port if port is not None else BIND_PORT
    try:
        bind_port = int(raw_port)
    except (TypeError, ValueError):
        raise ConfigError(
            f"HUAYOUSHU_BIND_PORT 必须是数字（例如 8000），当前是「{raw_port}」。"
        ) from None
    if bind_port < 1024 or bind_port > 65535:
        raise ConfigError(
            f"HUAYOUSHU_BIND_PORT 必须在 1024–65535 之间，当前是 {bind_port}。"
            "低于 1024 的端口需要管理员权限，而且更容易和系统服务冲突。"
        )

    if bind_host in WILDCARD_HOSTS:
        raise ConfigError(
            f"监听地址不能是「{bind_host or '空'}」：那等于让所有网卡（含公网）都能连进来。\n"
            "本机请用 127.0.0.1；要让组员访问，请用 Tailscale Serve 或绑定本机的 Tailscale 地址。"
        )

    loopback = _is_loopback(bind_host)
    tailnet_kind = _tailnet_address(bind_host)

    notes: list[str] = []

    if remote_mode == "off":
        if not loopback:
            raise ConfigError(
                f"私人网络模式是关闭的，但监听地址是「{bind_host}」（不是本机回环）。\n"
                "只允许 127.0.0.1 / localhost / ::1。想让组员访问，必须同时设置：\n"
                "  $env:HUAYOUSHU_ENV=\"trial\"\n"
                "  $env:HUAYOUSHU_REMOTE_MODE=\"tailscale\"\n"
                "（development 环境永远只能是本机）"
            )
        return {
            "env": env_name,
            "host": bind_host,
            "port": bind_port,
            "remote_mode": "off",
            "remote_label": REMOTE_MODE_LABELS["off"],
            "tailscale_mode": ts_mode,
            "tailscale_label": TAILSCALE_MODE_LABELS[ts_mode],
            "loopback": True,
            "tailnet_bind": None,
            "access_label": "仅本机",
            "url_local": f"http://127.0.0.1:{bind_port}",
            "url_remote": None,
            "notes": notes,
        }

    # remote_mode == "tailscale"
    if env_name != "trial":
        raise ConfigError(
            f"当前环境是「{env_name}」，不能开启私人网络远程访问。\n"
            "远程访问只允许在 trial（试用）环境开启：development 是本机个人账本，"
            "test 是自动化测试（更不能开放端口）。\n"
            "如果确实要给组员用，请改成 $env:HUAYOUSHU_ENV=\"trial\" 再启动。"
        )

    if ts_mode == "serve":
        if not loopback:
            raise ConfigError(
                f"HUAYOUSHU_TAILSCALE_MODE=serve 时应用必须继续监听本机回环，"
                f"当前却是「{bind_host}」。\n"
                "Serve 负责把 Tailscale 域名转发到 127.0.0.1:端口，应用自己不需要监听外网卡。\n"
                "想直接监听 Tailscale 地址的话，请把 HUAYOUSHU_TAILSCALE_MODE 改成 bind。"
            )
        remote_url = "由 Tailscale Serve 提供（https://<本机名>.<tailnet>.ts.net）"
    else:  # bind
        if tailnet_kind is None:
            raise ConfigError(
                f"HUAYOUSHU_TAILSCALE_MODE=bind 时，监听地址必须是你这台机器的 Tailscale 地址"
                f"（100.64.0.0/10 或 fd7a:115c:a1e0::/48），当前是「{bind_host}」。\n"
                "可以用 `tailscale ip -4` 查到；查不到就说明 Tailscale 没登录。\n"
                "更推荐 serve 模式（应用仍只监听 127.0.0.1）。"
            )
        remote_url = f"http://{bind_host}:{bind_port}"
        notes.append(
            "直接监听 Tailscale 地址时没有 HTTPS：仅在私人网络内短期试用，"
            "不要在公共 Wi-Fi 下使用，也不要转发给网络之外的人。"
        )

    return {
        "env": env_name,
        "host": bind_host,
        "port": bind_port,
        "remote_mode": "tailscale",
        "remote_label": REMOTE_MODE_LABELS["tailscale"],
        "tailscale_mode": ts_mode,
        "tailscale_label": TAILSCALE_MODE_LABELS[ts_mode],
        "loopback": loopback,
        "tailnet_bind": tailnet_kind,
        "access_label": "私人网络（Tailscale）",
        "url_local": f"http://127.0.0.1:{bind_port}",
        "url_remote": remote_url,
        "notes": notes,
    }


def bind_summary() -> dict[str, object]:
    """当前配置下的监听/访问说明（校验失败会抛 ConfigError）。"""
    return resolve_bind()


def access_label() -> str:
    """给 /api/health 与前端用的一句话：本机 or 私人网络。"""
    if REMOTE_MODE == "tailscale" and ENV == "trial":
        return "私人网络（Tailscale）"
    return "仅本机"


def describe() -> str:
    """启动时打印的一段话：让用的人一眼看到自己在哪个环境、连的是哪个库、谁能访问。"""
    try:
        bind = resolve_bind()
        access_line = f"Access:      {bind['access_label']}（{bind['host']}:{bind['port']}）"
        if bind["url_remote"]:
            access_line += f" → 远程：{bind['url_remote']}"
    except ConfigError as exc:  # 配置错时仍要把环境/路径打出来，方便排查
        access_line = f"Access:      配置有问题，无法确定（{str(exc).splitlines()[0]}）"
    return "\n".join(
        [
            f"Environment: {ENV}（{ENV_LABELS.get(ENV, '未知环境')}）",
            f"Database:    {DB_PATH}",
            f"Upload dir:  {UPLOAD_DIR}",
            f"Backup dir:  {BACKUP_DIR}",
            access_line,
        ]
    )


def startup_report() -> dict[str, str]:
    """给 /api/health 与日志用的结构化信息（不含密钥）。

    注意：`/api/health` **不会**返回这里面的路径字段，只挑非敏感的部分。
    """
    return {
        "env": ENV,
        "env_label": ENV_LABELS.get(ENV, "未知环境"),
        "db_path": str(DB_PATH),
        "db_path_source": DB_PATH_SOURCE,
        "upload_dir": str(UPLOAD_DIR),
        "backup_dir": str(BACKUP_DIR),
        "version": APP_VERSION,
        "access": access_label(),
        "remote_mode": REMOTE_MODE,
        "tailscale_mode": TAILSCALE_MODE,
    }

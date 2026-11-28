"""FastAPI 入口。

开发期：前端跑在 5173（Vite），后端跑在 8000。
演示/交付：先 npm run build，再由这里用同一个 8000 端口托管 frontend/dist。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, db
from .services import personas as personas_service
from .services import image_import
from .routers import admin_personas as admin_personas_router
from .routers import ai as ai_router
from .routers import auth as auth_router
from .routers import data as data_router
from .routers import image_importer, import_confirm, importer as importer_router
from .routers import memory as memory_router
from .routers import preferences as preferences_router
from .routers import overview as overview_router
from .routers import plan as plan_router
from .routers import purchases as purchases_router
from .routers import stats as stats_router
from .routers import transactions as transactions_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
)
logger = logging.getLogger("huayoushu")

DIST_DIR = config.PROJECT_ROOT / "frontend" / "dist"


def _guard_unscoped_data() -> None:
    """试用/测试环境里如果还有「没有 user_id」的旧记录，就不要启动。

    为什么不自动归给某个账号：那些账单是别人（很可能是创作者自己）的真实数据，
    猜一个所有者等于悄悄把别人的账挂到试用者名下。宁可停下来让人决定怎么处理。
    """
    if config.ENV == "development":
        return
    with db.connect() as conn:
        orphans = db.unscoped_counts(conn)
    if orphans:
        detail = "、".join(f"{table} {count} 条" for table, count in orphans.items())
        raise RuntimeError(
            "这个环境（"
            + config.ENV
            + "）的数据库里有还没归属到账号的旧业务记录："
            + detail
            + "。程序不会猜这些数据属于谁，也不会把它们分给新建用户。"
            "请先在开发环境确认这些数据，备份后清空，或手动指定归属，再启动试用环境。"
        )




@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动前检查：环境名合法、路径可建可写、试用/测试不指向正式库。
    # 有任何致命问题就让异常抛出去——宁可起不来，也不能悄悄连上正式数据库。
    warnings = config.validate_paths()
    # 监听/访问模式也在这里校验：development 想开远程、或者绑 0.0.0.0，直接停止启动。
    bind = config.bind_summary()
    warnings.extend(bind["notes"])
    for line in config.describe().splitlines():
        logger.info(line)
    for message in warnings:
        logger.warning(message)
    db.init_db()
    with db.connect() as conn:
        # 第一次启动时放三条可编辑的示例人设（只在表里一条都没有时写入）。
        personas_service.ensure_seed(conn)
    # 上次进程如果在识别途中被杀，日志会停在 running；启动时标成 interrupted（额度不回退）
    try:
        settled = image_import.settle_stale_running()
        if settled:
            logger.info("清理了 %s 条中断的图片识别记录", settled)
    except Exception:  # noqa: BLE001 - 清理失败不该阻止启动
        logger.warning("清理中断的图片识别记录失败（不影响使用）")
    logger.info("数据库已就绪：%s", config.DB_PATH)
    _guard_unscoped_data()
    logger.info("文本模型：%s", "已配置" if config.text_ai_configured() else "未配置（不影响现有功能）")
    logger.info("图片模型：%s", "已配置" if config.vision_ai_configured() else "未配置（截图识别用）")
    yield


app = FastAPI(title=f"{config.APP_NAME} API", version=config.APP_VERSION, lifespan=lifespan)

# 阶段 3C：私人网络（Tailscale）访问。CORS **不**因为远程访问而放宽：
# Serve 是反向代理，浏览器访问的是同一个源（https://<本机名>.ts.net），
# 根本不需要跨域；把 ts.net 域名加进来只会多一个口子。
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 这些请求头**从不**被当成身份来源。要么伪造者白费力气，要么直接把请求打回去：
# 早点拒绝比"忽略"更安全——有人真的以为它生效时，会以为权限坏了。
SPOOFED_IDENTITY_HEADERS = ("x-user-id", "x-userid", "x-user", "x-env", "x-role", "x-admin")


def _allowed_hosts() -> set[str]:
    hosts = {"127.0.0.1", "localhost", "::1", "testserver"}
    if config.PUBLIC_HOST:
        hosts.add(config.PUBLIC_HOST)
    return hosts


@app.middleware("http")
async def request_guard(request: Request, call_next):
    """试用环境下的两道门：Host 白名单 + 拒绝伪造身份的请求头。

    - Host 白名单只在 trial 生效：development 只监听回环，不存在"外部来源"。
      允许本机名、配置的 Tailscale 主机名、以及任何 `*.ts.net`（Tailscale 域名）。
    - 身份只能来自服务端会话 Cookie，任何 `X-User-Id` 之类的头都直接 400。
    """
    for header in SPOOFED_IDENTITY_HEADERS:
        if request.headers.get(header):
            return JSONResponse(
                status_code=400,
                content={"detail": "不支持用请求头指定身份：请用账号登录，系统只认服务端会话。"},
            )

    if config.ENV == "trial":
        raw_host = (request.headers.get("host") or "").strip().lower()
        host = raw_host.split(":")[0].rstrip(".")
        if host and host not in _allowed_hosts() and not host.endswith(".ts.net"):
            return JSONResponse(
                status_code=400,
                content={
                    "detail": (
                        "这个访问地址不在允许范围内。私人网络试用只允许 Tailscale 域名"
                        "（*.ts.net）或本机地址；请用 Tailscale 提供给你的地址打开，"
                        "不要把服务端口直接暴露到公网。"
                    )
                },
            )

    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    """把 Pydantic 的英文报错整理成一句人话，学生看得懂。"""
    messages: list[str] = []
    for error in exc.errors():
        location = [str(part) for part in error.get("loc", []) if part not in ("body", "query", "path")]
        text = str(error.get("msg", "输入不合法")).replace("Value error, ", "")
        field = ".".join(location)
        messages.append(f"{field}：{text}" if field else text)
    unique = list(dict.fromkeys(messages))
    return JSONResponse(status_code=422, content={"detail": "输入有误 → " + "；".join(unique)})


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception):
    """兜底：出错时只说一句人话，绝不把堆栈、路径或配置回给浏览器。

    细节写进服务端日志（不含密钥与账单内容），浏览器只看到一句提示 + 时间。
    """
    logger.exception("未处理的异常：%s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "detail": "服务器内部出错了。请稍后重试；如果一直这样，请把终端窗口里的报错发给开发者。"
        },
    )


app.include_router(auth_router.router)
app.include_router(plan_router.router)
app.include_router(transactions_router.router)
app.include_router(purchases_router.router)
app.include_router(overview_router.router)
app.include_router(data_router.router)
app.include_router(importer_router.router)
app.include_router(import_confirm.router)
app.include_router(image_importer.router)
app.include_router(stats_router.router)
app.include_router(ai_router.router)
app.include_router(memory_router.router)
app.include_router(preferences_router.router)
app.include_router(admin_personas_router.router)


@app.get("/api/health")
def health():
    """健康检查。

    刻意**不返回任何绝对路径**（数据库、上传目录、备份目录都不给）：
    这个接口以后可能被别的设备访问，路径会泄露这台机器的目录结构。
    只给"活着、什么版本、哪个环境、库是否就绪"这类必要信息。
    """
    return {
        "ok": True,
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "env": config.ENV,
        "env_label": config.ENV_LABELS.get(config.ENV, "未知环境"),
        "database": {"configured": True, "kind": config.classify_db_path(config.DB_PATH)[1]},
        # 只说"能不能被别的设备访问"，不给主机名、端口之外的任何网络细节。
        "access": {
            "mode": "tailnet" if config.access_label() != "仅本机" else "local",
            "label": config.access_label(),
        },
    }



# --- 前端静态资源（只在 build 之后存在）---

if (DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="接口不存在，请检查路径")
    index = DIST_DIR / "index.html"
    if index.exists():
        candidate = (DIST_DIR / full_path).resolve()
        if candidate.is_file() and DIST_DIR.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(index)
    raise HTTPException(
        status_code=503,
        detail="前端还没有构建。请在 frontend 目录运行 npm install 和 npm run build，或开发期用 npm run dev 打开 5173。",
    )

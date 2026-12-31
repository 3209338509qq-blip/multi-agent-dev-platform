"""FastAPI 入口：挂载 API 路由 + 生命周期管理。"""
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, WebSocketException
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.headers import PrivateAPIResponses
from app.config import get_settings
from app.database import init_db
from app.services.event_bus import event_bus
from app.services.readiness import check_dependencies

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("madp")

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期：建表，恢复中断的运行，注入事件持久化回调。"""
    await init_db()
    app.state.project_runs = {}
    event_bus.set_persistence(True)
    try:
        await recover_interrupted_project_runs()
        logger.info("Platform started (v%s, sandbox=%s)", __version__, settings.sandbox_backend)
        yield
    finally:
        await shutdown_project_runs(app)
        from app.services.preview_runner import preview_runner
        await preview_runner.stop_all()
        event_bus.set_persistence(False)
        logger.info("Platform shutting down")


async def check_browser_origin(conn: HTTPConnection) -> None:
    """CORS alone does not prevent a preview tab from sending a form POST or opening a socket."""
    if conn.scope.get("method") in {"GET", "HEAD", "OPTIONS"}:
        return
    origin = conn.headers.get("origin")
    if origin is None:  # CLI and other non-browser clients
        return
    scheme = "https" if conn.scope.get("scheme") in {"https", "wss"} else "http"
    if origin == f"{scheme}://{conn.headers.get('host')}" or origin in settings.cors_origin_list:
        return
    if conn.scope["type"] == "websocket":
        raise WebSocketException(code=1008)
    raise HTTPException(403, "不接受来自其他网页的操作，请在工作台中重试")


app = FastAPI(
    dependencies=[Depends(check_browser_origin)],
    title="Multi-Agent Dev Platform",
    version=__version__,
    description="输入软件需求，自动完成 需求分析→架构→编码→测试→Review→Git 交付 的闭环平台",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Digest", "X-Delivery-Commit"],
)
app.add_middleware(PrivateAPIResponses)

# 挂载 API 路由
from app.api.project_queries import router as queries_router
from app.api.project_runs import recover_interrupted_project_runs, router as runs_router, shutdown_project_runs
from app.api.projects import router as projects_router
from app.api.skills import router as skills_router
from app.api.system import router as system_router
from app.api.websocket import router as ws_router
app.include_router(projects_router)
for project_router in (queries_router, runs_router):
    app.include_router(project_router, prefix="/api/projects", tags=["projects"])
app.include_router(skills_router)
app.include_router(system_router)
app.include_router(ws_router)


@app.get("/health", tags=["system"])
async def health() -> dict:
    return {
        "status": "ok",
        "service": "multi-agent-dev-platform",
        "version": __version__,
        "sandbox_backend": get_settings().sandbox_backend,
    }


@app.get("/health/ready", tags=["system"])
async def readiness() -> JSONResponse:
    checks = await check_dependencies()
    ready = "error" not in checks.values()
    return JSONResponse(
        {"status": "ready" if ready else "unavailable", "checks": checks},
        status_code=200 if ready else 503,
        headers={"Cache-Control": "no-store"},
    )

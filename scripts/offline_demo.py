"""Run the real platform with a fixed vocabulary-app scenario and local services."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from app import database
from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.git import GitAgent
from app.agents.registry import set_registry
from app.agents.test_agent import TestAgent, _prepare_local_sources, _run_command
from app.api.projects import create_project
from app.main import app
from app.models import AgentRole, Project, TaskStatus
from app.orchestrator import AgentRegistry
from app.schemas import ProjectCreate
from app.services import artifacts, workspace_files

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "dailywords"
DIST = ROOT / "frontend" / "dist"
WORDS_PYTHON = os.environ["MADP_WORDS_PYTHON"]
WORDS_PORT = int(os.environ.get("MADP_DEMO_WORDS_PORT", "8189"))
DEMO_NAME = "六级单词学习助手"
DEMO_REQUIREMENT = "每天抽取六级单词，支持查看释义、收藏单词、标记掌握和查看学习进度。"
PLAN = [
    ("architect", "设计词汇学习系统架构", []),
    ("backend", "交付抽词、收藏与学习记录 API", ["architect"]),
    ("frontend", "交付中文词汇学习界面", ["architect"]),
    ("test", "运行词汇应用后端业务测试", ["backend", "frontend"]),
    ("review", "检查后端与界面交付文件", ["test"]),
    ("git", "将成果提交到项目工作区", ["review"]),
]


def _seed_file(workspace: Path, relative: Path, data: bytes) -> None:
    try:
        workspace_files.create_binary(workspace, relative, data)
    except FileExistsError:
        # A rerun must keep the learner's edits. Reject links and non-files.
        with workspace_files.regular_file(workspace, relative):
            pass


def _seed_component(workspace: Path, component: str) -> None:
    folder = EXAMPLE / component
    for file in sorted(folder.rglob("*")):
        relative = file.relative_to(EXAMPLE)
        if not artifacts.allowed(relative.parts) or file.suffix not in {".py", ".txt", ".md", ".html"}:
            continue
        with workspace_files.regular_file(EXAMPLE, relative) as stream:
            _seed_file(workspace, Path("src") / relative, stream.read())


class DemoTestAgent(TestAgent):
    """Use the preinstalled vocabulary environment and the platform's report checks."""

    async def run(self, ctx: AgentContext) -> AgentResult:
        with TemporaryDirectory(prefix="madp-demo-tests-") as tmp:
            root = Path(tmp)
            backend = await _prepare_local_sources(Path(ctx.workspace_path), root)
            report = root / "report.xml"
            env = {key: os.environ[key] for key in ("PATH", "LANG", "TMPDIR") if key in os.environ}
            env["DATABASE_URL"] = f"sqlite:///{root / 'test.db'}"
            code, log = await _run_command(
                [WORDS_PYTHON, "-B", "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider",
                 f"--junitxml={report}"], backend, env=env,
            )
            return self._report(report, code, log, smoke_only=False)


class DemoAgent(BaseAgent):
    """Fixed outputs for model-driven steps, with real file and test operations."""

    def __init__(self, role: AgentRole) -> None:
        self.role = role

    async def run(self, ctx: AgentContext) -> AgentResult:
        # Give the presenter time to show the task and event transitions.
        await asyncio.sleep(1.2)
        workspace = Path(ctx.workspace_path)
        source = workspace / "src"
        if self.role == AgentRole.PM:
            inputs = ctx.input_data or {}
            output = {
                "project_name": inputs.get("project_name", DEMO_NAME),
                "requirement": inputs.get("requirement", DEMO_REQUIREMENT),
                "scenario": DEMO_NAME,
                "tasks": [
                    {"role": role, "title": title, "depends_on": dependencies}
                    for role, title, dependencies in PLAN
                ],
            }
        elif self.role == AgentRole.ARCHITECT:
            architecture = Path("src/架构说明.md")
            text = "# 六级单词学习助手\n\nFastAPI 提供抽词、收藏与学习记录接口。SQLite 保存进度，浏览器界面展示释义与学习历史。\n"
            _seed_file(workspace, architecture, text.encode())
            output = {"file": architecture.name, "stack": ["FastAPI", "SQLite", "HTML"]}
        elif self.role in (AgentRole.BACKEND, AgentRole.FRONTEND):
            component = self.role.value
            await asyncio.to_thread(_seed_component, workspace, component)
            output = {"directory": f"src/{component}", "scenario": DEMO_NAME}
        else:
            files = ("架构说明.md", "backend/app/main.py", "frontend/index.html")
            if any(not (source / file).is_file() for file in files):
                return AgentResult(TaskStatus.FAILED, error="演示交付文件缺失")
            output = {"checked_files": list(files), "mode": "固定交付清单检查", "verdict": "FILES_CHECKED",
                      "summary": "已核对架构说明、后端入口和前端页面是否存在。离线演示未执行模型代码审查。"}
        return AgentResult(TaskStatus.SUCCESS, output)


platform_lifespan = app.router.lifespan_context


@asynccontextmanager
async def demo_lifespan(application):
    registry = AgentRegistry()
    for role in (AgentRole.PM, AgentRole.ARCHITECT, AgentRole.BACKEND, AgentRole.FRONTEND, AgentRole.REVIEW):
        registry.register(DemoAgent(role))
    registry.register(DemoTestAgent(python=WORDS_PYTHON))
    registry.register(GitAgent())
    set_registry(registry)
    async with platform_lifespan(application):
        async with database.async_session_factory() as db:
            empty = await db.scalar(select(Project.id).limit(1)) is None
        if empty:
            await create_project(ProjectCreate(
                name=DEMO_NAME,
                description="固定词汇应用示例，用于离线演示完整交付流程。",
                requirement=DEMO_REQUIREMENT,
            ))
        yield


app.router.lifespan_context = demo_lifespan
app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="demo-assets")
demo_html = (DIST / "index.html").read_text(encoding="utf-8").replace(
    "</head>", '<meta name="madp-mode" content="offline-demo">'
    f'<meta name="madp-demo-words-port" content="{WORDS_PORT}"></head>',
)


@app.middleware("http")
async def local_demo_only(request, call_next):
    path = request.url.path.rstrip("/")
    if path.startswith("/api/system/") or path.endswith("/publish-github"):
        return JSONResponse({"detail": "离线演示不访问模型配置或发布仓库。"}, status_code=403,
                            headers={"Cache-Control": "no-store"})
    return await call_next(request)


@app.get("/", include_in_schema=False)
async def demo_home():
    return HTMLResponse(demo_html, headers={
        "Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN", "Referrer-Policy": "same-origin",
        "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'",
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/demo-health", include_in_schema=False)
async def demo_health():
    return {"mode": "madp-offline-demo"}

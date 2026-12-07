"""Run the real platform with a fixed vocabulary-app scenario and local services."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from app import database
from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.git import GitAgent
from app.agents.registry import set_registry
from app.agents.test_agent import _run_command
from app.api.projects import create_project
from app.main import app
from app.models import AgentRole, Project, TaskStatus
from app.orchestrator import AgentRegistry
from app.schemas import ProjectCreate

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "dailywords"
DIST = ROOT / "frontend" / "dist"
WORDS_PYTHON = os.environ["MADP_WORDS_PYTHON"]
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


class DemoAgent(BaseAgent):
    """Fixed outputs for model-driven steps, with real file and test operations."""

    def __init__(self, role: AgentRole) -> None:
        self.role = role

    async def run(self, ctx: AgentContext) -> AgentResult:
        # Give the presenter time to show the task and event transitions.
        await asyncio.sleep(1.2)
        source = Path(ctx.workspace_path) / "src"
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
            source.mkdir(exist_ok=True)
            architecture = source / "架构说明.md"
            architecture.write_text(
                "# 六级单词学习助手\n\nFastAPI 提供抽词、收藏与学习记录接口。"
                "SQLite 保存进度，浏览器界面展示释义与学习历史。\n",
                encoding="utf-8",
            )
            output = {"file": architecture.name, "stack": ["FastAPI", "SQLite", "HTML"]}
        elif self.role in (AgentRole.BACKEND, AgentRole.FRONTEND):
            component = self.role.value
            copytree(EXAMPLE / component, source / component, dirs_exist_ok=True)
            output = {"directory": f"src/{component}", "scenario": DEMO_NAME}
        elif self.role == AgentRole.TEST:
            with TemporaryDirectory(prefix="madp-demo-tests-") as tmp:
                code, log = await _run_command(
                    [WORDS_PYTHON, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                    source / "backend",
                    env={**os.environ, "DATABASE_URL": f"sqlite:///{Path(tmp) / 'test.db'}"},
                )
            output = {"exit_code": code, "output": log.strip()}
            if code:
                return AgentResult(TaskStatus.FAILED, output, "词汇应用测试失败")
        else:
            files = ("架构说明.md", "backend/app/main.py", "frontend/index.html")
            if any(not (source / file).is_file() for file in files):
                return AgentResult(TaskStatus.FAILED, error="演示交付文件缺失")
            output = {"checked_files": list(files), "mode": "固定交付清单检查"}
        return AgentResult(TaskStatus.SUCCESS, output)


platform_lifespan = app.router.lifespan_context


@asynccontextmanager
async def demo_lifespan(application):
    registry = AgentRegistry()
    for role in (AgentRole.PM, AgentRole.ARCHITECT, AgentRole.BACKEND, AgentRole.FRONTEND,
                 AgentRole.TEST, AgentRole.REVIEW):
        registry.register(DemoAgent(role))
    registry.register(GitAgent())
    set_registry(registry)
    async with platform_lifespan(application):
        async with database.async_session_factory() as db:
            if await db.scalar(select(Project.id).limit(1)) is None:
                await create_project(ProjectCreate(
                    name=DEMO_NAME,
                    description="固定词汇应用示例，用于离线演示完整交付流程。",
                    requirement=DEMO_REQUIREMENT,
                ), db)
        yield


app.router.lifespan_context = demo_lifespan
app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="demo-assets")
demo_html = (DIST / "index.html").read_text(encoding="utf-8").replace(
    "</head>", '<meta name="madp-mode" content="offline-demo"></head>',
)


@app.get("/", include_in_schema=False)
async def demo_home():
    return HTMLResponse(demo_html)


@app.get("/demo-health", include_in_schema=False)
async def demo_health():
    return {"mode": "madp-offline-demo"}

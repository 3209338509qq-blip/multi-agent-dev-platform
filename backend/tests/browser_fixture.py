"""仅供 Playwright 启动的测试应用，复用真实 FastAPI、Agent 和数据库。"""

import asyncio
import json
import os
from pathlib import Path

import uvicorn

from app.agents import AgentResult, BaseAgent, ScriptedAgent
from app.agents import registry as registry_module
from app.agents.backend import BackendAgent
from app.agents.frontend import FrontendAgent
from app.agents.pm import PMAgent
from app.agents.git import GitAgent
from app.agents.test_agent import TestAgent
from app.llm.fake import FakeProvider
from app.main import app
from app.models import AgentRole, Event as StoredEvent, TaskStatus
from app.orchestrator import AgentRegistry
from app.services.event_bus import EVENT_PAGE_SIZE, Event, event_bus

state = Path(os.environ["MADP_E2E_STATE"])
plan = {
    "project_name": "验收项目",
    "requirements": [{"id": "FIXTURE"}],
    "acceptance_criteria": ["支持中文"],
    "tasks": [
        {"role": "architect"},
        {"role": "backend", "depends_on": ["architect"]},
        {"role": "frontend", "depends_on": ["architect"]},
        {"role": "test", "depends_on": ["backend", "frontend"]},
        {"role": "review", "depends_on": ["test"]},
        {"role": "git", "depends_on": ["review"]},
    ],
}
architecture = {"api_design": [{"path": "/demo"}], "database_schema": [{"table": "demo"}]}


def response(data):
    return FakeProvider(script={"text": json.dumps(data, ensure_ascii=False)})


def check_handoff(ctx, upstream, expected):
    parent, = ctx.input_data["upstream_outputs"].values()
    assert parent["agent_role"] == upstream
    for field, value in expected.items():
        assert parent["output_data"][field] == ctx.input_data[field] == value
    assert ctx.input_data["requirement"].startswith("验收")
    if "配置" in ctx.input_data["requirement"]:
        assert ctx.config == {"acceptance_flag": "配置保留"}


class CheckedArchitect(BaseAgent):
    role = AgentRole.ARCHITECT

    async def run(self, ctx):
        check_handoff(ctx, "pm", {"acceptance_criteria": ["支持中文"]})
        return AgentResult(status=TaskStatus.SUCCESS, output_data=architecture)


class CheckedBackend(BackendAgent):
    async def run(self, ctx):
        check_handoff(ctx, "architect", architecture)
        if "暂停" in ctx.input_data["requirement"]:
            release = state / f"release-{ctx.project_id}"
            try:
                while not release.exists():
                    await asyncio.sleep(0.02)
            finally:
                (state / f"stopped-{ctx.project_id}").touch()
        result = await super().run(ctx)
        if result.status == TaskStatus.SUCCESS:
            source = Path(ctx.workspace_path) / "src/backend"
            if not ctx.config.get("iterations"):
                (source / ".fixture-secret").write_text("hidden fixture")
            (source / "raw.bin").write_bytes(b"\x00\xff\x10")
            if "断言失败" in ctx.input_data["requirement"]:
                (source / "tests/test_demo.py").write_text(
                    'def test_delivery():\n    assert False, "fixture assertion failed"\n',
                    encoding="utf-8",
                )
        return result


class CheckedFrontend(FrontendAgent):
    async def run(self, ctx):
        check_handoff(ctx, "architect", architecture)
        result = await super().run(ctx)
        if ctx.config.get("iterations") and result.status == TaskStatus.SUCCESS:
            (Path(ctx.workspace_path) / "src/frontend/index.html").write_text(
                "<p>验收前端 · 新增筛选</p>\n", encoding="utf-8"
            )
        return result


registry = AgentRegistry()
registry.register(PMAgent(response(plan)))
registry.register(CheckedArchitect())
registry.register(CheckedBackend(response({"files": [
    {"path": "说明.txt", "content": "成果验收：你好，世界！\n"},
    {"path": "tests/test_demo.py", "content": "def test_delivery():\n    assert 2 + 2 == 4\n"},
    {"path": "requirements.txt", "content": "# No additional packages for this fixture\n"},
]})))
registry.register(CheckedFrontend(response({"files": [
    {"path": "index.html", "content": "<p>验收前端</p>\n"},
]})))
registry.register(TestAgent())
registry.register(ScriptedAgent(AgentRole.REVIEW))
registry.register(GitAgent())
registry_module._registry = registry


@app.post("/api/e2e/projects/{project_id}/legacy-events")
async def seed_legacy_events(project_id: str):
    """插入真实旧格式行，最后用一个正常的通知触发现有回放代码。"""
    count = EVENT_PAGE_SIZE + 10
    async with event_bus.transaction() as (db, events):
        db.add_all(StoredEvent(project_id=project_id, type="legacy_fixture", payload={"seq": 0}) for _ in range(count))
        events.append(Event(type="fixture_history_ready", project_id=project_id))
    return {"count": count}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ["MADP_E2E_BACKEND_PORT"]))

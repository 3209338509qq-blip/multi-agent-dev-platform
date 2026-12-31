"""Orchestrator 集成测试：真实 DB + 离线 Agent，验证完整调度闭环。"""
import asyncio
import pytest
from pathlib import Path
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import ScriptedAgent
from app.agents.registry import get_registry, set_registry
from app.config import Settings, get_settings
import app.database as db_mod
from app.models import (
    AgentRole, Base, Project, ProjectStatus, Task, TaskDependency, TaskStatus,
)
from app.orchestrator import Orchestrator, AgentRegistry
from app.services.event_bus import EventBus
from app.services.memory import MemoryService


@pytest.fixture
async def setup_db(tmp_path, monkeypatch):
    """每个测试用独立临时 DB，monkeypatch 确保所有模块看到同一引擎。"""
    db_url = f"sqlite+aiosqlite:///{tmp_path}/test.db"
    ws_root = str(tmp_path / "workspace")
    Path(ws_root).mkdir(parents=True, exist_ok=True)

    new_engine = db_mod.create_async_engine(db_url, echo=False)
    new_factory = db_mod.async_sessionmaker(new_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "engine", new_engine)
    monkeypatch.setattr(db_mod, "async_session_factory", new_factory)

    async with new_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    settings = Settings(
        _env_file=None,
        database_url=db_url,
        workspace_root=ws_root,
        max_parallel_tasks=2,
        agent_timeout_seconds=30,
        task_max_retries=2,
    )
    event_bus = EventBus()
    memory = MemoryService(ws_root)
    yield {"settings": settings, "event_bus": event_bus, "memory": memory, "ws_root": ws_root, "tmp_path": tmp_path}
    await new_engine.dispose()


async def _create_project_with_tasks(tmp_path: Path, tasks_def: list[dict], ws_root: str) -> str:
    async with db_mod.async_session_factory() as db:
        project = Project(
            id="test-proj-001",
            name="Test Project",
            requirement="test requirement",
            status=ProjectStatus.PLANNING,
            workspace_path=str(Path(ws_root) / "projects" / "test-proj-001"),
            config={},
        )
        db.add(project)
        for td in tasks_def:
            task = Task(
                id=td["id"],
                project_id="test-proj-001",
                agent_role=AgentRole(td["role"]),
                title=td["title"],
                status=TaskStatus.PENDING,
                max_retries=td.get("max_retries", 2),
                input_data=td.get("input_data"),
            )
            db.add(task)
        await db.flush()
        for td in tasks_def:
            for dep_id in td.get("deps", []):
                db.add(TaskDependency(task_id=td["id"], depends_on_id=dep_id))
        await db.commit()
    Path(ws_root) / "projects" / "test-proj-001" / ".agent"
    (Path(ws_root) / "projects" / "test-proj-001" / ".agent").mkdir(parents=True, exist_ok=True)
    return "test-proj-001"


@pytest.mark.asyncio
async def test_linear_dag_success(setup_db):
    """PM → Architect → Backend → Git，全部 SUCCESS。"""
    ctx = setup_db
    tasks_def = [
        {"id": "t-pm", "role": "pm", "title": "需求分析"},
        {"id": "t-arch", "role": "architect", "title": "架构设计", "deps": ["t-pm"]},
        {"id": "t-be", "role": "backend", "title": "后端开发", "deps": ["t-arch"]},
        {"id": "t-git", "role": "git", "title": "Git 提交", "deps": ["t-be"]},
    ]
    project_id = await _create_project_with_tasks(ctx["tmp_path"], tasks_def, ctx["ws_root"])

    registry = AgentRegistry()
    for role in ["pm", "architect", "backend", "git"]:
        registry.register(ScriptedAgent(AgentRole(role)))

    orch = Orchestrator(project_id, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    result = await orch.run()

    assert result == ProjectStatus.COMPLETED
    async with db_mod.async_session_factory() as db:
        from sqlalchemy import select
        res = await db.execute(select(Task).where(Task.project_id == project_id))
        tasks = list(res.scalars().all())
        for t in tasks:
            assert t.status == TaskStatus.SUCCESS, f"Task {t.id} expected SUCCESS, got {t.status.value}"


@pytest.mark.asyncio
async def test_parallel_tasks(setup_db):
    """Architect → (Backend + Frontend) 并行 → Git。"""
    ctx = setup_db
    tasks_def = [
        {"id": "t-arch", "role": "architect", "title": "架构设计"},
        {"id": "t-be", "role": "backend", "title": "后端开发", "deps": ["t-arch"]},
        {"id": "t-fe", "role": "frontend", "title": "前端开发", "deps": ["t-arch"]},
        {"id": "t-git", "role": "git", "title": "Git 提交", "deps": ["t-be", "t-fe"]},
    ]
    project_id = await _create_project_with_tasks(ctx["tmp_path"], tasks_def, ctx["ws_root"])

    registry = AgentRegistry()
    for role in ["architect", "backend", "frontend", "git"]:
        registry.register(ScriptedAgent(AgentRole(role)))

    orch = Orchestrator(project_id, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    result = await orch.run()
    assert result == ProjectStatus.COMPLETED


@pytest.mark.asyncio
async def test_retry_then_success(setup_db):
    """任务首次失败，重试成功。"""
    ctx = setup_db
    tasks_def = [{"id": "t-1", "role": "pm", "title": "任务1", "max_retries": 2}]
    project_id = await _create_project_with_tasks(ctx["tmp_path"], tasks_def, ctx["ws_root"])

    class FailThenOkAgent(ScriptedAgent):
        def __init__(self):
            super().__init__(AgentRole.PM)
            self._fail_count = 0
        async def run(self, ctx_agent):
            self.run_count += 1
            if self._fail_count < 1:
                self._fail_count += 1
                return await super().run(ctx_agent)
            self._script = {"behavior": "success"}
            return await super().run(ctx_agent)

    registry = AgentRegistry()
    agent = FailThenOkAgent()
    agent._script = {"behavior": "fail", "error": "first attempt"}
    registry.register(agent)

    orch = Orchestrator(project_id, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    result = await orch.run()

    assert result == ProjectStatus.COMPLETED
    async with db_mod.async_session_factory() as db:
        task = await db.get(Task, "t-1")
        assert task.status == TaskStatus.SUCCESS
        assert task.retry_count >= 1


@pytest.mark.parametrize(("role", "entry", "limit"), [
    ("backend", "app.py", 24000), ("frontend", "index.html", 6000),
])
async def test_generation_retries_keep_requirements_without_replaying_failed_output(setup_db, role, entry, limit):
    from unittest.mock import AsyncMock
    from app.agents.backend import BackendAgent
    from app.agents.frontend import FrontendAgent
    from app.agents.generated_files import WORKSPACE_GUIDE
    from app.llm import LLMProvider, SchemaValidationError

    ctx = setup_db
    project_id = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "generate", "role": role, "title": "生成代码", "max_retries": 2,
         "input_data": {"api_design": [{"path": "/api/returns"}]}},
    ], ctx["ws_root"])
    provider = AsyncMock(spec=LLMProvider)
    provider.generate_json.side_effect = [
        SchemaValidationError("private provider diagnostic"),
        {"files": [{"path": "stale.txt", "content": "discarded source"}, {"path": "../invalid", "content": ""}]},
        {"files": [{"path": entry, "content": "valid source"}]},
    ]
    agent = (BackendAgent if role == "backend" else FrontendAgent)(provider)
    agent.run = AsyncMock(wraps=agent.run)
    registry = AgentRegistry()
    registry.register(agent)
    orch = Orchestrator(project_id, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await orch.run() == ProjectStatus.COMPLETED

    assert [call.args[0].retry_count for call in agent.run.await_args_list] == [0, 1, 2]
    requests = provider.generate_json.await_args_list
    assert [call.kwargs["max_tokens"] for call in requests] == [limit] * 3
    first, retry, last = [call.args[0] for call in requests]
    assert first[0].content.endswith(WORKSPACE_GUIDE)
    assert "上次生成未完成" not in first[0].content
    assert retry[0].content.startswith(first[0].content)
    guidance = retry[0].content[len(first[0].content):]
    assert all(term in guidance for term in ("上次生成未完成", "完整 JSON", "files", "不减少功能与测试"))
    assert retry[1:] == first[1:] and last == retry
    assert "test requirement" in first[1].content and "/api/returns" in first[1].content
    for message in last:
        assert "private provider diagnostic" not in message.content
        assert "discarded source" not in message.content
    root = Path(ctx["ws_root"]) / "projects" / project_id / "src" / role
    assert (root / entry).read_text() == "valid source"
    assert not (root / "stale.txt").exists()
    async with db_mod.async_session_factory() as db:
        task = await db.get(Task, "generate")
        assert task.status == TaskStatus.SUCCESS and task.retry_count == 2


@pytest.mark.asyncio
async def test_cascade_block_on_failure(setup_db):
    """PM 最终失败 → 下游 BLOCKED → 项目 FAILED。"""
    ctx = setup_db
    tasks_def = [
        {"id": "t-pm", "role": "pm", "title": "PM", "max_retries": 0},
        {"id": "t-arch", "role": "architect", "title": "Arch", "deps": ["t-pm"]},
        {"id": "t-be", "role": "backend", "title": "BE", "deps": ["t-arch"]},
    ]
    project_id = await _create_project_with_tasks(ctx["tmp_path"], tasks_def, ctx["ws_root"])

    registry = AgentRegistry()
    registry.register(ScriptedAgent(AgentRole.PM, {"behavior": "fail", "error": "permanent failure"}))
    registry.register(ScriptedAgent(AgentRole.ARCHITECT))
    registry.register(ScriptedAgent(AgentRole.BACKEND))

    orch = Orchestrator(project_id, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    result = await orch.run()

    assert result == ProjectStatus.FAILED
    async with db_mod.async_session_factory() as db:
        pm = await db.get(Task, "t-pm")
        arch = await db.get(Task, "t-arch")
        be = await db.get(Task, "t-be")
        assert pm.status == TaskStatus.FAILED
        assert arch.status == TaskStatus.BLOCKED
        assert be.status == TaskStatus.BLOCKED


@pytest.mark.asyncio
async def test_events_emitted(setup_db):
    """验证事件序列。"""
    ctx = setup_db
    tasks_def = [{"id": "t-1", "role": "pm", "title": "PM"}]
    project_id = await _create_project_with_tasks(ctx["tmp_path"], tasks_def, ctx["ws_root"])

    registry = AgentRegistry()
    registry.register(ScriptedAgent(AgentRole.PM))

    orch = Orchestrator(project_id, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    await orch.run()

    events = ctx["event_bus"].get_project_events(project_id)
    types = [e.type for e in events]
    assert "project_started" in types
    assert "agent_started" in types
    assert "agent_completed" in types
    assert "task_completed" in types
    assert "project_completed" in types


async def test_upstream_artifacts_reach_developers(setup_db):
    """依赖顺序之外，实际的架构 JSON 也必须送到开发 Agent。"""
    ctx = setup_db
    project_id = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "arch", "role": "architect", "title": "架构"},
        {"id": "backend", "role": "backend", "title": "后端", "deps": ["arch"]},
        {"id": "frontend", "role": "frontend", "title": "前端", "deps": ["arch"]},
    ], ctx["ws_root"])
    architecture = {"api_design": [{"path": "/members", "method": "GET"}],
                    "database_schema": [{"table": "members"}]}
    registry = AgentRegistry()
    registry.register(ScriptedAgent(AgentRole.ARCHITECT, {"output": architecture}))
    received = {}

    class CaptureAgent(ScriptedAgent):
        async def run(self, agent_ctx):
            received[self.role] = agent_ctx.input_data
            # 前端看到的 running 状态必须来自数据库，而不只是内存调度器。
            async with db_mod.async_session_factory() as db:
                task = await db.get(Task, agent_ctx.task_id)
                assert task.status == TaskStatus.RUNNING
                assert task.started_at is not None
            return await super().run(agent_ctx)

    for role in (AgentRole.BACKEND, AgentRole.FRONTEND):
        registry.register(CaptureAgent(role))
    orch = Orchestrator(project_id, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await orch.run() == ProjectStatus.COMPLETED
    for role in (AgentRole.BACKEND, AgentRole.FRONTEND):
        assert received[role]["api_design"] == architecture["api_design"]
        assert received[role]["database_schema"] == architecture["database_schema"]
        assert received[role]["requirement"] == "test requirement"
        assert received[role]["upstream_outputs"]["arch"]["output_data"] == architecture


async def test_invalid_persisted_graph_fails_promptly(setup_db):
    ctx = setup_db
    project_id = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "a", "role": "backend", "title": "A", "deps": ["b"]},
        {"id": "b", "role": "frontend", "title": "B", "deps": ["a"]},
    ], ctx["ws_root"])
    orch = Orchestrator(project_id, AgentRegistry(), ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await asyncio.wait_for(orch.run(), timeout=2) == ProjectStatus.FAILED
    async with db_mod.async_session_factory() as db:
        assert (await db.get(Project, project_id)).status == ProjectStatus.FAILED


async def test_timeout_is_not_overwritten_as_completed(setup_db):
    ctx = setup_db
    ctx["settings"].agent_timeout_seconds = 0.02
    project_id = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "slow", "role": "backend", "title": "Slow", "max_retries": 0},
    ], ctx["ws_root"])
    registry = AgentRegistry()
    registry.register(ScriptedAgent(AgentRole.BACKEND, {"delay": 1}))
    orch = Orchestrator(project_id, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await orch.run() == ProjectStatus.FAILED
    async with db_mod.async_session_factory() as db:
        assert (await db.get(Project, project_id)).status == ProjectStatus.FAILED


async def test_retry_delay_does_not_hold_up_independent_branch(setup_db):
    ctx = setup_db
    pid = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "api", "role": "backend", "title": "API", "max_retries": 1},
        {"id": "ui", "role": "frontend", "title": "UI"},
        {"id": "check", "role": "review", "title": "Review", "deps": ["ui"]},
    ], ctx["ws_root"])
    retrying = asyncio.Event()
    def observe(event):
        if event.type == "task_retrying":
            retrying.set()

    ctx["event_bus"].subscribe(observe)
    order = []

    class Branch(ScriptedAgent):
        async def run(self, task):
            if self.role == AgentRole.FRONTEND:
                await retrying.wait()
            order.append(self.role)
            return await super().run(task)

    registry = AgentRegistry()
    registry.register(Branch(AgentRole.BACKEND, {"behavior": "fail"}))
    registry.register(Branch(AgentRole.FRONTEND))
    registry.register(Branch(AgentRole.REVIEW))
    orch = Orchestrator(pid, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await asyncio.wait_for(orch.run(), 5) == ProjectStatus.FAILED
    assert order == [AgentRole.BACKEND, AgentRole.FRONTEND, AgentRole.REVIEW, AgentRole.BACKEND]


async def test_parallel_attempts_track_estimates_without_charging_siblings_or_retries(setup_db):
    from app.agents import AgentResult
    from app.llm import LLMResponse
    from app.llm.usage import charge_estimate, record_usage

    ctx = setup_db
    pid = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "api", "role": "backend", "title": "API"},
        {"id": "ui", "role": "frontend", "title": "UI"},
    ], ctx["ws_root"])
    barrier = asyncio.Barrier(2)

    class MeteredAgent(ScriptedAgent):
        async def run(self, task):
            if task.retry_count:
                charge_estimate(17)
                return AgentResult(TaskStatus.SUCCESS)
            charge_estimate(11 if task.task_id == "api" else 41)
            await barrier.wait()
            record_usage(LLMResponse("response", "test", total_tokens=7))
            if task.task_id == "api":
                charge_estimate(2)
                raise RuntimeError("retry once")
            return AgentResult(TaskStatus.SUCCESS)

    registry = AgentRegistry()
    for role in (AgentRole.BACKEND, AgentRole.FRONTEND):
        registry.register(MeteredAgent(role))
    orch = Orchestrator(pid, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await asyncio.wait_for(orch.run(), 5) == ProjectStatus.COMPLETED
    events = ctx["event_bus"].get_project_events(pid)
    by_attempt = {(e.task_id, e.type): (e.payload["total_tokens"], e.payload["attempt_estimated_tokens"])
                  for e in events if e.type in ("agent_completed", "agent_failed")}
    assert by_attempt == {
        ("api", "agent_failed"): (7, 13), ("ui", "agent_completed"): (7, 41),
        ("api", "agent_completed"): (0, 17),
    }
    assert events[-1].payload["estimated_tokens"] == 71
    assert events[-1].payload["run_tokens"] == 85


async def test_budget_blocks_next_model_request_without_task_retries(setup_db):
    from sqlalchemy import select
    from app.llm.fake import FakeProvider
    from app.models import AgentRun

    ctx = setup_db
    ctx["settings"].project_token_budget = 80
    pid = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "api", "role": "backend", "title": "API"},
        {"id": "ui", "role": "frontend", "title": "UI", "deps": ["api"]},
    ], ctx["ws_root"])
    provider = FakeProvider()

    class ModelAgent(ScriptedAgent):
        async def run(self, task):
            await provider.generate_json([], {})
            return await super().run(task)

    registry = AgentRegistry()
    for role in (AgentRole.BACKEND, AgentRole.FRONTEND):
        registry.register(ModelAgent(role, {"prompt_tokens": 999}))
    orch = Orchestrator(pid, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await orch.run() == ProjectStatus.FAILED
    assert provider.call_count == 1
    async with db_mod.async_session_factory() as db:
        run = await db.scalar(select(AgentRun).where(AgentRun.task_id == "api"))
        assert (run.prompt_tokens, run.completion_tokens, run.model) == (50, 30, "fake-model")
        task = await db.get(Task, "ui")
        assert task.retry_count == 0 and "80/80" in task.error


async def _repair_fixture(ctx, debugger, *, budget=80, rounds=3):
    from app.agents import AgentResult, BaseAgent

    pid = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "qa", "role": "test", "title": "测试"},
        {"id": "cr", "role": "review", "title": "审查", "deps": ["qa"]},
    ], ctx["ws_root"])
    # The API has claimed the project before handing it to the orchestrator.
    # Leaving it in planning made the fake tester crash before returning its evidence.
    async with db_mod.async_session_factory() as db:
        (await db.get(Project, pid)).status = ProjectStatus.CODING
        await db.commit()
    settings = ctx["settings"]
    settings.project_token_budget = budget
    settings.debug_max_rounds = rounds

    class FailingTests(BaseAgent):
        role = AgentRole.TEST

        async def run(self, context):
            async with db_mod.async_session_factory() as db:
                assert (await db.get(Project, pid)).status == ProjectStatus.TESTING
            return AgentResult(TaskStatus.FAILED, error="broken output", output_data={"output": "failed"})

    registry = AgentRegistry()
    registry.register(FailingTests())
    registry.register(debugger)
    return Orchestrator(pid, registry, ctx["event_bus"], ctx["memory"], settings)


async def test_test_conflict_keeps_the_original_diagnostics_without_publishing_model_text(setup_db):
    from app.agents.debug import DebugAgent
    from app.llm.fake import FakeProvider

    fake = FakeProvider({"text": '{"test_conflict":true,"root_cause":"untrusted","fixes":[]}'})
    orch = await _repair_fixture(setup_db, DebugAgent(fake))
    assert await orch.run() == ProjectStatus.FAILED
    assert fake.call_count == 1
    async with db_mod.async_session_factory() as db:
        task = await db.get(Task, "qa")
        assert task.status == TaskStatus.FAILED
        assert task.output_data == {"output": "failed", "repair_blocked": "test_conflict"}
        assert "未修改源码" in task.error and "untrusted" not in task.error
        assert (await db.get(Task, "cr")).status == TaskStatus.BLOCKED


async def test_repair_budget_stops_next_request_and_exposes_reason(setup_db):
    from app.agents.debug import DebugAgent
    from app.llm.fake import FakeProvider
    from app.models import AgentRun
    from sqlalchemy import select

    fake = FakeProvider({"text": '{"root_cause":"bug","fixes":[{"path":"app.py","content":"new"}]}'})
    orch = await _repair_fixture(setup_db, DebugAgent(fake))
    source = Path(setup_db["ws_root"]) / "projects/test-proj-001/src/backend/app.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("old")
    assert await orch.run() == ProjectStatus.FAILED
    assert fake.call_count == 1
    async with db_mod.async_session_factory() as db:
        task = await db.get(Task, "qa")
        assert "80/80" in task.error
        assert (await db.get(Task, "cr")).status == TaskStatus.BLOCKED
        runs = list(await db.scalars(select(AgentRun).where(AgentRun.agent_role == AgentRole.DEBUG)))
        assert sum(run.prompt_tokens + run.completion_tokens for run in runs) == 80


async def test_repair_exhaustion_does_not_repeat_unchanged_tests(setup_db):
    from sqlalchemy import select
    from app.models import AgentRun

    orch = await _repair_fixture(setup_db, ScriptedAgent(AgentRole.DEBUG), rounds=1)
    assert await orch.run() == ProjectStatus.FAILED
    async with db_mod.async_session_factory() as db:
        assert list(await db.scalars(select(AgentRun.agent_role).order_by(AgentRun.started_at))) == [
            AgentRole.TEST, AgentRole.DEBUG, AgentRole.TEST,
        ]


async def test_cancel_interrupts_inflight_repair(setup_db):
    from app.agents import BaseAgent
    from app.models import AgentRun, RunStatus
    from sqlalchemy import select

    started = asyncio.Event()
    stopped = asyncio.Event()

    class WaitingDebug(BaseAgent):
        role = AgentRole.DEBUG

        async def run(self, context):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

    orch = await _repair_fixture(setup_db, WaitingDebug())
    async with asyncio.timeout(3):
        running = asyncio.create_task(orch.run())
        await started.wait()
        await orch.cancel()
        assert await running == ProjectStatus.CANCELLED
    assert stopped.is_set()
    async with db_mod.async_session_factory() as db:
        assert (await db.get(Task, "qa")).status == TaskStatus.CANCELLED
        assert await db.scalar(select(AgentRun.status).where(AgentRun.agent_role == AgentRole.DEBUG)) == RunStatus.CANCELLED


async def test_docker_preflight_fails_before_model_call(setup_db, monkeypatch):
    import app.agents.test_agent as runner

    monkeypatch.setattr(runner, "which", lambda name: None)
    ctx = setup_db
    pid = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "pm", "role": "pm", "title": "需求分析"},
    ], ctx["ws_root"])
    pm = ScriptedAgent(AgentRole.PM)
    registry = AgentRegistry()
    registry.register(pm)
    registry.register(runner.TestAgent(sandbox_backend="docker"))
    orch = Orchestrator(pid, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await orch.run() == ProjectStatus.FAILED
    assert pm.run_count == 0
    terminal = ctx["event_bus"].get_project_events(pid)[-1]
    assert "Docker" in terminal.payload["reason"]
    assert terminal.payload["run_tokens"] == 0


@pytest.mark.parametrize("edited_during", [AgentRole.TEST, AgentRole.REVIEW])
async def test_concurrent_source_edit_stops_delivery_before_git(setup_db, edited_during):
    ctx = setup_db
    phases = [
        {"id": "test", "role": "test", "title": "测试"},
        {"id": "review", "role": "review", "title": "审查", "deps": ["test"]},
        {"id": "git", "role": "git", "title": "提交", "deps": ["review"]},
    ]
    pid = await _create_project_with_tasks(ctx["tmp_path"], phases, ctx["ws_root"])
    source = Path(ctx["ws_root"]) / "projects" / pid / "src" / "app.py"
    source.parent.mkdir()
    source.write_text("initial")

    class EditingAgent(ScriptedAgent):
        async def run(self, context):
            source.write_text("external change")
            return await super().run(context)

    registry = AgentRegistry()
    for role in (AgentRole.TEST, AgentRole.REVIEW, AgentRole.GIT, AgentRole.DEBUG):
        registry.register(EditingAgent(role) if role == edited_during else ScriptedAgent(role))
    orch = Orchestrator(pid, registry, ctx["event_bus"], ctx["memory"], ctx["settings"])
    assert await orch.run() == ProjectStatus.FAILED
    assert registry.get(edited_during).run_count == 1
    assert registry.get(AgentRole.GIT).run_count == registry.get(AgentRole.DEBUG).run_count == 0
    assert source.read_text() == "external change"
    async with db_mod.async_session_factory() as db:
        task = await db.get(Task, edited_during.value)
        assert "源码已变化" in task.error

@pytest.mark.asyncio
async def test_backend_stages_replay_in_one_attempt_and_never_publish_source(setup_db):
    import json
    from sqlalchemy import select
    from app.agents.backend import BackendAgent
    from app.llm.fake import FakeProvider
    from app.models import AgentRun
    from app.services.event_bus import read_project_events
    from app.services.event_types import AGENT_COMPLETED, AGENT_STAGE, AGENT_STARTED

    ctx = setup_db
    registry = AgentRegistry()
    bus = ctx["event_bus"]
    bus.set_persistence(True)
    pid = await _create_project_with_tasks(ctx["tmp_path"], [
        {"id": "be", "role": "backend", "title": "后端"},
        {"id": "git", "role": "git", "title": "提交", "deps": ["be"]},
    ], ctx["ws_root"])

    class SplitProvider(FakeProvider):
        async def generate_json(self, messages, **options):
            files = ([{"path": "tests/test_app.py", "content": "def test_api(): assert True"}] if self.call_count else [
                {"path": "app.py", "content": "app = 'never expose implementation'"},
                {"path": "requirements.txt", "content": "fastapi"},
            ])
            self._script = {"text": json.dumps({"files": files})}
            return await super().generate_json(messages, **options)

    provider = SplitProvider()
    registry.register(BackendAgent(provider, split_tests=True))
    registry.register(ScriptedAgent(AgentRole.GIT))
    result = await Orchestrator(pid, registry, bus, ctx["memory"], ctx["settings"]).run()
    assert result == ProjectStatus.COMPLETED and provider.call_count == 2
    async with db_mod.async_session_factory() as session:
        run = (await session.scalars(select(AgentRun).where(AgentRun.task_id == "be"))).one()
        events = [e for e in await read_project_events(session, pid) if e.run_id == run.id]
        assert [e.type for e in events] == [AGENT_STARTED, AGENT_STAGE, AGENT_STAGE, AGENT_COMPLETED]
        assert [e.payload for e in events[1:3]] == [
            {"role": "backend", "stage": "implementation"}, {"role": "backend", "stage": "tests"},
        ]
        assert (run.prompt_tokens, run.completion_tokens) == (100, 60)

"""v1.0 产品级功能与安全边界测试：Debug 闭环、路径安全、环境隔离、异步 Git 与新增 API。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.database as db_module
from app.agents import AgentContext, AgentResult, BaseAgent, ScriptedAgent
from app.agents import registry as registry_module
from app.agents.debug import DebugAgent
from app.agents.git import GitAgent
from app.agents.test_agent import TestAgent as PipelineTestAgent
from app.llm.fake import FakeProvider
from app.main import app
from app.models import AgentRole, AgentRun, Project, ProjectStatus, Task, TaskDependency, TaskStatus
from app.orchestrator import AgentRegistry, Orchestrator
from app.services.event_bus import EventBus
from app.services.memory import MemoryService


async def test_debug_agent_blocks_path_traversal_and_writes_safe_fix(tmp_path):
    backend = tmp_path / "src" / "backend"
    backend.mkdir(parents=True)
    (backend / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (backend / ".env").write_text("SECRET=do-not-read\n", encoding="utf-8")

    # 1. 路径穿越必须被拦截
    malicious_llm = FakeProvider(script={"text": json.dumps({
        "root_cause": "escape",
        "fixes": [{"path": "../../escape.txt", "content": "pwn"}],
    })})
    ctx = AgentContext(
        task_id="d1", project_id="p1", agent_role=AgentRole.DEBUG,
        title="修复", description="", workspace_path=tmp_path,
        input_data={"error_output": "AssertionError"},
    )
    bad = await DebugAgent(malicious_llm).run(ctx)
    assert bad.status == TaskStatus.FAILED
    assert not (tmp_path / "escape.txt").exists()
    assert "do-not-read" not in malicious_llm.last_messages[-1].content

    # 2. 合法修复写入 src/backend
    good_llm = FakeProvider(script={"text": json.dumps({
        "root_cause": "减号写错为加号",
        "fixes": [{"path": "calc.py", "content": "def add(a, b):\n    return a + b\n"}],
        "explanation": "修正加法实现",
    }, ensure_ascii=False)})
    ok = await DebugAgent(good_llm).run(ctx)
    assert ok.status == TaskStatus.SUCCESS
    assert ok.output_data["fixes_applied"] == ["calc.py"]
    assert "return a + b" in (backend / "calc.py").read_text(encoding="utf-8")


async def test_git_agent_async_init_gitignore_and_commit(tmp_path):
    src = tmp_path / "src" / "backend"
    src.mkdir(parents=True)
    (src / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / ".env").write_text("LLM_API_KEY=secret\n", encoding="utf-8")

    ctx = AgentContext(
        task_id="g1", project_id="p1", agent_role=AgentRole.GIT,
        title="Git 交付", description="", workspace_path=tmp_path,
    )
    res = await GitAgent().run(ctx)
    assert res.status == TaskStatus.SUCCESS
    assert res.output_data["hash"]
    assert (tmp_path / ".gitignore").is_file()

    # 第二次无变更应幂等成功
    res2 = await GitAgent().run(ctx)
    assert res2.status == TaskStatus.SUCCESS
    assert res2.output_data["hash"] is None


async def test_test_agent_strips_sensitive_host_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-super-secret-host-key")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret-db")
    backend = tmp_path / "src" / "backend"
    tests = backend / "tests"
    tests.mkdir(parents=True)
    (backend / "requirements.txt").write_text("# empty\n", encoding="utf-8")
    (tests / "test_env.py").write_text(
        "import os\n"
        "def test_no_secret_leak():\n"
        "    assert 'LLM_API_KEY' not in os.environ\n"
        "    assert 'DATABASE_URL' not in os.environ\n",
        encoding="utf-8",
    )
    res = await PipelineTestAgent().run(AgentContext(
        task_id="t1", project_id="p1", agent_role=AgentRole.TEST,
        title="测试", description="", workspace_path=tmp_path,
    ))
    assert res.status == TaskStatus.SUCCESS, res.error


async def test_orchestrator_test_debug_test_self_healing(tmp_path, monkeypatch):
    db_file = tmp_path / "heal.db"
    ws_root = tmp_path / "ws"
    monkeypatch.setattr(db_module, "engine", db_module.create_async_engine(f"sqlite+aiosqlite:///{db_file}"))
    monkeypatch.setattr(
        db_module, "async_session_factory",
        db_module.async_sessionmaker(db_module.engine, expire_on_commit=False),
    )
    await db_module.init_db()

    project_id = "heal-proj"
    (ws_root / "projects" / project_id / ".agent").mkdir(parents=True)
    async with db_module.async_session_factory() as db:
        db.add(Project(
            id=project_id, name="自愈测试", description="", status=ProjectStatus.ARCHITECTING,
            workspace_path=str(ws_root / "projects" / project_id), config={}, requirement="测试自愈",
        ))
        t_test = Task(id="t-test", project_id=project_id, agent_role=AgentRole.TEST, title="测试", max_retries=0)
        t_rev = Task(id="t-rev", project_id=project_id, agent_role=AgentRole.REVIEW, title="审查", max_retries=0)
        db.add_all([t_test, t_rev])
        await db.flush()
        db.add(TaskDependency(task_id="t-rev", depends_on_id="t-test"))
        await db.commit()

    state = {"fixed": False, "test_calls": 0, "debug_calls": 0}

    class FlakyThenPassTest(BaseAgent):
        role = AgentRole.TEST

        async def run(self, ctx: AgentContext) -> AgentResult:
            state["test_calls"] += 1
            if not state["fixed"]:
                return AgentResult(status=TaskStatus.FAILED, error="assert 1 == 2", output_data={"output": "FAILED test_a"})
            return AgentResult(status=TaskStatus.SUCCESS, output_data={"passed": 1, "failed": 0})

    class FixingDebug(BaseAgent):
        role = AgentRole.DEBUG

        async def run(self, ctx: AgentContext) -> AgentResult:
            state["debug_calls"] += 1
            assert "FAILED test_a" in ctx.input_data["error_output"]
            state["fixed"] = True
            return AgentResult(status=TaskStatus.SUCCESS, output_data={"fixes_applied": ["app.py"]}, prompt_tokens=10, completion_tokens=5)

    reg = AgentRegistry()
    reg.register(FlakyThenPassTest())
    reg.register(FixingDebug())
    reg.register(ScriptedAgent(AgentRole.REVIEW))

    settings = SimpleNamespace(
        max_parallel_tasks=2, agent_timeout_seconds=30, task_max_retries=0,
        debug_max_rounds=2, project_token_budget=0,
    )
    orch = Orchestrator(project_id, reg, EventBus(), MemoryService(str(ws_root)), settings)
    final_status = await orch.run()

    assert final_status == ProjectStatus.COMPLETED
    assert state == {"fixed": True, "test_calls": 2, "debug_calls": 1}

    async with db_module.async_session_factory() as db:
        runs = list(await db.scalars(select(AgentRun).where(AgentRun.project_id == project_id)))
        assert any(r.agent_role == AgentRole.DEBUG and r.prompt_tokens == 10 for r in runs)
    await db_module.engine.dispose()


async def test_v1_product_apis_status_metrics_iterate_delete_and_github_validation(tmp_path, monkeypatch):
    db_file = tmp_path / "api.db"
    ws_root = tmp_path / "ws"
    monkeypatch.setenv("WORKSPACE_ROOT", str(ws_root))
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-must-not-appear")
    monkeypatch.setattr(db_module, "engine", db_module.create_async_engine(f"sqlite+aiosqlite:///{db_file}"))
    monkeypatch.setattr(
        db_module, "async_session_factory",
        db_module.async_sessionmaker(db_module.engine, expire_on_commit=False),
    )
    from app.config import get_settings
    get_settings.cache_clear()
    await db_module.init_db()

    # 注册轻量 ScriptedAgent 覆盖全局 registry
    reg = AgentRegistry()
    for role in AgentRole:
        reg.register(ScriptedAgent(role))
    old_reg = registry_module._registry
    registry_module._registry = reg

    app.state.project_run_lock = __import__("asyncio").Lock()
    app.state.project_runs = {}

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. 系统状态不泄露密钥
            st = await client.get("/api/system/status")
            assert st.status_code == 200
            assert st.json()["version"] == "1.0.0"
            assert "sk-secret-must-not-appear" not in st.text

            # 2. 创建并查询指标
            created = await client.post("/api/projects", json={"name": "产品验证", "requirement": "初始需求"})
            assert created.status_code == 201
            pid = created.json()["id"]
            ws_dir = Path(created.json()["workspace_path"])
            assert ws_dir.is_dir()

            m = await client.get(f"/api/projects/{pid}/metrics")
            assert m.status_code == 200
            assert m.json()["total_runs"] == 0

            # 3. GitHub 仓库名校验拒绝非法路径/参数
            bad_gh = await client.post(f"/api/projects/{pid}/publish-github", json={"repo_name": "../bad"})
            assert bad_gh.status_code == 422

            # 4. 标记已完成并触发增量迭代
            async with db_module.async_session_factory() as db:
                proj = await db.get(Project, pid)
                proj.status = ProjectStatus.COMPLETED
                await db.commit()

            it = await client.post(f"/api/projects/{pid}/iterate", json={"feedback": "新增深色模式"})
            assert it.status_code == 200
            assert it.json()["iteration"] == 1
            # 等待后台 ScriptedAgent 任务完成
            running_entry = app.state.project_runs.get(pid)
            if running_entry:
                await running_entry[1]

            detail = (await client.get(f"/api/projects/{pid}")).json()
            assert "[迭代需求 #1]" in detail["requirement"]
            assert "新增深色模式" in detail["requirement"]

            m2 = (await client.get(f"/api/projects/{pid}/metrics")).json()
            assert m2["total_runs"] >= 1

            # 5. 删除项目并清理工作区
            deleted = await client.delete(f"/api/projects/{pid}")
            assert deleted.status_code == 200
            assert not ws_dir.exists()
            assert (await client.get(f"/api/projects/{pid}")).status_code == 404
    finally:
        registry_module._registry = old_reg
        get_settings.cache_clear()
        await db_module.engine.dispose()

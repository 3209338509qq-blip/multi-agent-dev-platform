"""项目交付报告导出 API 与内容测试。"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import app.database as db_mod
from app.config import get_settings
from app.main import app
from app.models import AgentRole, AgentRun, Base, Event, Project, ProjectStatus, RunStatus, Task, TaskStatus


@pytest.fixture(autouse=True)
async def setup_report_db(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{tmp_path}/report_test.db"
    new_engine = db_mod.create_async_engine(db_url, echo=False)
    new_factory = db_mod.async_sessionmaker(new_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "engine", new_engine)
    monkeypatch.setattr(db_mod, "async_session_factory", new_factory)
    monkeypatch.setattr(get_settings(), "workspace_root", str(tmp_path / "workspace"))
    monkeypatch.setenv("LLM_API_KEY", "sk-must-never-leak-in-report")
    async with new_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await new_engine.dispose()


@pytest.mark.asyncio
async def test_export_project_report_markdown_and_errors():
    now = datetime(2026, 12, 19, 1, 0, 0, tzinfo=timezone.utc)
    async with db_mod.async_session_factory() as db:
        db.add(Project(
            id="rep-1",
            name="个人记账本",
            requirement="支持收入支出记录与月度报表",
            status=ProjectStatus.COMPLETED,
            workspace_path="workspace/projects/rep-1",
            config={"skill_ids": ["acceptance-plan"], "github_url": "https://github.com/example/ledger"},
            created_at=now,
            updated_at=now,
        ))
        db.add_all([
            Task(
                id="t-test", project_id="rep-1", agent_role=AgentRole.TEST, title="自动测试",
                status=TaskStatus.SUCCESS,
                output_data={"passed": 8, "failed": 0, "skipped": 0, "total": 8, "exit_code": 0, "sandbox": "docker"},
            ),
            Task(
                id="t-rev", project_id="rep-1", agent_role=AgentRole.REVIEW, title="代码审查",
                status=TaskStatus.SUCCESS,
                output_data={
                    "verdict": "APPROVE",
                    "summary": "整体实现清晰，无阻断缺陷",
                    "issues": [{"severity": "low", "file": "app/main.py", "line": 12, "description": "可补充文档注释"}],
                },
            ),
            Task(
                id="t-git", project_id="rep-1", agent_role=AgentRole.GIT, title="Git 交付",
                status=TaskStatus.SUCCESS,
                output_data={"hash": "abc123def456"},
            ),
        ])
        db.add(AgentRun(
            id="run-1", project_id="rep-1", task_id="t-test", agent_role=AgentRole.TEST,
            status=RunStatus.SUCCESS, prompt_tokens=120, completion_tokens=30, duration_ms=1500, started_at=now,
        ))
        db.add_all([
            Event(project_id="rep-1", type="agent_completed", run_id="run-1",
                  payload={"total_tokens": 170, "estimated_tokens": 111}),
            Event(project_id="rep-1", type="project_failed", payload={"estimated_tokens": 111}),
            Event(project_id="rep-1", type="project_completed", payload={"estimated_tokens": 222}),
        ])
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/projects/missing/report")).status_code == 404
        assert (await client.get("/api/projects/rep-1/report?format=pdf")).status_code == 422

        resp = await client.get("/api/projects/rep-1/report")
        assert resp.status_code == 200
        assert "text/markdown" in resp.headers["content-type"]
        assert "report-rep-1.md" in resp.headers["content-disposition"]
        body = resp.text
        assert "# 个人记账本 · 交付报告" in body
        assert "支持收入支出记录与月度报表" in body
        assert "120 / 30 / 170" in body
        assert "最近一次运行加载的技能**：暂无记录" in body
        assert "333 Token" in body and "本地估算" in body
        metrics = (await client.get("/api/projects/rep-1/metrics")).raise_for_status().json()
        assert metrics["total_tokens"] == 170
        assert metrics["estimated_tokens"] == 333
        assert metrics["runs"][0]["estimated_tokens"] is None
        history = (await client.get("/api/projects/rep-1/events")).raise_for_status().json()
        assert next(e for e in history if e["type"] == "agent_completed")["run_id"] == "run-1"
        assert "https://github.com/example/ledger" in body
        assert "通过 8 / 失败 0 / 跳过 0 / 共 8 项" in body
        assert "Docker 容器沙箱" in body
        assert "审查通过 (APPROVE)" in body
        assert "[低] `app/main.py:12` 可补充文档注释" in body
        assert "abc123def456" in body
        assert "sk-must-never-leak-in-report" not in body


@pytest.mark.asyncio
async def test_report_keeps_run_counts_and_loaded_skills_separate_from_current_configuration():
    async with db_mod.async_session_factory() as db:
        db.add(Project(id="counts", name="记录核对", requirement="统计运行", status=ProjectStatus.COMPLETED,
                       workspace_path="workspace/projects/counts", config={"skill_ids": ["new-selection"]}))
        await db.flush()
        db.add(Task(id="task", project_id="counts", agent_role=AgentRole.BACKEND, title="开发"))
        await db.flush()
        db.add_all([AgentRun(id=str(i), project_id="counts", task_id="task", agent_role=AgentRole.BACKEND,
                             status=RunStatus.SUCCESS, duration_ms=39900) for i in range(3)])
        for event, payload in [
            ("project_started", {}),
            ("agent_started", {"skill_ids": ["previous"]}),
            ("project_failed", {}),
            ("project_started", {}),
            ("agent_started", {"skill_ids": ["webapp-testing"]}),
            ("agent_started", {"skill_ids": ["webapp-testing"]}),
            ("agent_started", {"role": "debug"}),
            ("project_completed", {}),
        ]:
            db.add(Event(project_id="counts", type=event, payload=payload))
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        url = "/api/projects/counts/report"
        body = (await client.get(url)).raise_for_status().text
        assert "| 项目启动次数 | 2 |" in body
        assert "| Agent 执行次数（含重试） | 3 |" in body
        assert "2m0s" in body and "1m60s" not in body
        assert "当前配置的技能**：new-selection" in body
        assert "最近一次运行加载的技能**：webapp-testing" in body
        assert "previous" not in body and body.count("webapp-testing") == 1
        async with db_mod.async_session_factory() as db:
            db.add(Event(project_id="counts", type="project_started", payload={}))
            db.add(Event(project_id="counts", type="agent_started", payload={"skill_ids": []}))
            await db.commit()
        assert "最近一次运行加载的技能**：无" in (await client.get(url)).text


@pytest.mark.asyncio
async def test_usage_preserves_large_totals_and_ignores_invalid_event_counts():
    large = 2**31 + 1
    counts = [True, "unknown", "12", [], -1, None, large]
    async with db_mod.async_session_factory() as db:
        db.add(Project(id="usage", name="历史用量", workspace_path="workspace/projects/usage"))
        await db.flush()
        db.add(Task(id="task", project_id="usage", agent_role=AgentRole.BACKEND, title="开发"))
        await db.flush()
        for i, count in enumerate(counts):
            db.add(AgentRun(id=str(i), project_id="usage", task_id="task", agent_role=AgentRole.BACKEND,
                            status=RunStatus.SUCCESS))
            db.add(Event(project_id="usage", type="agent_completed", run_id=str(i), payload={
                "total_tokens": count, "estimated_tokens": 100, "attempt_estimated_tokens": count,
            }))
            db.add(Event(project_id="usage", type="project_failed", payload={"estimated_tokens": count}))
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        url = "/api/projects/usage"
        page = (await client.get(f"{url}/runs")).raise_for_status().json()
        assert sorted(run["total_tokens"] for run in page["items"]) == [0] * (len(counts) - 1) + [large]
        assert {r["id"]: r["estimated_tokens"] for r in page["items"]} == {
            str(i): large if count == large else None for i, count in enumerate(counts)
        }
        metrics = (await client.get(f"{url}/metrics")).raise_for_status().json()
        assert metrics["total_tokens"] == large
        assert metrics["estimated_tokens"] == large
        report = (await client.get(f"{url}/report")).raise_for_status().text
        assert f"0 / 0 / {large:,}" in report
        assert f"{large:,} Token" in report

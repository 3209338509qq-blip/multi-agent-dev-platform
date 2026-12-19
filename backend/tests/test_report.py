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
        assert "333 Token" in body and "本地估算" in body
        assert "https://github.com/example/ledger" in body
        assert "通过 8 / 失败 0 / 跳过 0 / 共 8 项" in body
        assert "Docker 容器沙箱" in body
        assert "审查通过 (APPROVE)" in body
        assert "[低] `app/main.py:12` 可补充文档注释" in body
        assert "abc123def456" in body
        assert "sk-must-never-leak-in-report" not in body

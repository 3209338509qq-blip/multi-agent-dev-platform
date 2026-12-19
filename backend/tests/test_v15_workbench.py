"""v1.5.0 工作台能力测试：项目编辑、成果在线编辑、历史文件一键恢复与报告 Token 对账。"""
from __future__ import annotations

import asyncio
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.database as db_mod
from app.config import get_settings
from app.main import app
from app.models import (
    AgentRole, AgentRun, Base, Event, Project, ProjectStatus, RunStatus, Task, TaskStatus,
)
from app.services.event_types import AGENT_COMPLETED, PROJECT_COMPLETED


@pytest.fixture(autouse=True)
async def setup_v15_db(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{tmp_path}/v15_test.db"
    new_engine = db_mod.create_async_engine(db_url, echo=False)
    new_factory = db_mod.async_sessionmaker(new_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "engine", new_engine)
    monkeypatch.setattr(db_mod, "async_session_factory", new_factory)
    monkeypatch.setattr(get_settings(), "workspace_root", str(tmp_path / "workspace"))
    app.state.project_run_lock = asyncio.Lock()
    app.state.project_runs = {}
    async with new_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield tmp_path / "workspace"
    await new_engine.dispose()


def _init_git_delivery(repo: Path, files: dict[str, bytes]) -> str:
    for rel, data in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@madp.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "delivery"], cwd=repo, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


@pytest.mark.asyncio
async def test_patch_project_planning_and_completed_guards():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/api/projects", json={
            "name": "初始名称",
            "requirement": "初始需求",
            "config": {"skill_ids": ["acceptance-plan"]},
        })
        assert created.status_code == 201
        pid = created.json()["id"]

        # planning 状态可编辑名称、需求与技能，并同步待运行 PM 任务
        patched = await client.patch(f"/api/projects/{pid}", json={
            "name": "新名称",
            "requirement": "更新后的需求内容",
            "description": "补充描述",
            "skill_ids": ["webapp-testing"],
        })
        assert patched.status_code == 200
        data = patched.json()
        assert data["name"] == "新名称"
        assert data["requirement"] == "更新后的需求内容"
        assert data["description"] == "补充描述"
        assert data["config"]["skill_ids"] == ["webapp-testing"]

        async with db_mod.async_session_factory() as db:
            pm = await db.scalar(select(Task).where(Task.project_id == pid, Task.agent_role == AgentRole.PM))
            assert pm.input_data["project_name"] == "新名称"
            assert pm.input_data["requirement"] == "更新后的需求内容"
            assert "更新后的需求内容" in pm.description

        # 非法参数校验
        assert (await client.patch(f"/api/projects/{pid}", json={"name": "   "})).status_code == 422
        assert (await client.patch(f"/api/projects/{pid}", json={"skill_ids": ["nonexistent"]})).status_code == 422
        assert (await client.patch("/api/projects/missing", json={"name": "x"})).status_code == 404

        # completed 状态不允许改 requirement，但允许改名称与技能
        async with db_mod.async_session_factory() as db:
            proj = await db.get(Project, pid)
            proj.status = ProjectStatus.COMPLETED
            await db.commit()

        assert (await client.patch(f"/api/projects/{pid}", json={"requirement": "偷改需求"})).status_code == 409
        renamed = await client.patch(f"/api/projects/{pid}", json={
            "name": "交付后改名",
            "skill_ids": ["verification-before-completion"],
        })
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "交付后改名"
        assert renamed.json()["config"]["skill_ids"] == ["verification-before-completion"]

        # 运行中项目禁止编辑
        async with db_mod.async_session_factory() as db:
            proj = await db.get(Project, pid)
            proj.status = ProjectStatus.CODING
            await db.commit()
        assert (await client.patch(f"/api/projects/{pid}", json={"name": "冲突改名"})).status_code == 409


@pytest.mark.asyncio
async def test_put_artifact_file_and_security_guards(tmp_path):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/api/projects", json={"name": "在线编辑", "requirement": "编辑文本"})
        pid = created.json()["id"]
        ws = Path(created.json()["workspace_path"])
        target = ws / "src" / "backend" / "notes.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("old content\n", encoding="utf-8")

        # 隐藏文件、路径穿越、不存在文件、NUL、超大文本均被拒绝
        (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
        outside = tmp_path / "outside.txt"
        outside.write_text("host", encoding="utf-8")
        (ws / "src" / "backend" / "link.txt").symlink_to(outside)

        assert (await client.put(f"/api/projects/{pid}/artifacts/file", json={"path": "../outside.txt", "content": "x"})).status_code == 403
        assert (await client.put(f"/api/projects/{pid}/artifacts/file", json={"path": ".env", "content": "x"})).status_code == 403
        assert (await client.put(f"/api/projects/{pid}/artifacts/file", json={"path": "src/backend/link.txt", "content": "x"})).status_code == 403
        assert (await client.put(f"/api/projects/{pid}/artifacts/file", json={"path": "src/backend/missing.txt", "content": "x"})).status_code == 404
        assert (await client.put(f"/api/projects/{pid}/artifacts/file", json={"path": "src/backend/notes.txt", "content": "bad\x00byte"})).status_code == 415
        huge = "中" * 100_000  # ~300 KB UTF-8 (> 256 KiB)
        assert (await client.put(f"/api/projects/{pid}/artifacts/file", json={"path": "src/backend/notes.txt", "content": huge})).status_code == 413

        # 正常编辑并读回验证
        updated = await client.put(f"/api/projects/{pid}/artifacts/file", json={
            "path": "src/backend/notes.txt",
            "content": "你好，MADP v1.5.0！\n",
        })
        assert updated.status_code == 200
        preview = (await client.get(f"/api/projects/{pid}/artifacts/file", params={"path": "src/backend/notes.txt"})).json()
        assert preview["content"] == "你好，MADP v1.5.0！\n"
        assert preview["size"] == len("你好，MADP v1.5.0！\n".encode("utf-8"))

        # 运行中禁止编辑
        async with db_mod.async_session_factory() as db:
            proj = await db.get(Project, pid)
            proj.status = ProjectStatus.TESTING
            await db.commit()
        assert (await client.put(f"/api/projects/{pid}/artifacts/file", json={
            "path": "src/backend/notes.txt",
            "content": "blocked",
        })).status_code == 409


@pytest.mark.asyncio
async def test_restore_delivery_file_from_git_commit():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/api/projects", json={"name": "恢复文件", "requirement": "Git 恢复"})
        pid = created.json()["id"]
        ws = Path(created.json()["workspace_path"])
        original = "原始交付内容\n".encode("utf-8")
        commit = _init_git_delivery(ws, {"src/backend/app.py": original})

        async with db_mod.async_session_factory() as db:
            proj = await db.get(Project, pid)
            proj.status = ProjectStatus.COMPLETED
            ev = Event(project_id=pid, type=PROJECT_COMPLETED, payload={"delivery": {"commit": commit}})
            db.add(ev)
            await db.flush()
            seq = ev.id
            await db.commit()

        # 篡改后删除工作区文件，再从历史提交恢复
        app_file = ws / "src" / "backend" / "app.py"
        app_file.write_text("broken", encoding="utf-8")
        res = await client.post(f"/api/projects/{pid}/deliveries/{seq}/restore-file", json={"path": "src/backend/app.py"})
        assert res.status_code == 200
        assert res.json()["status"] == "restored"
        assert app_file.read_bytes() == original

        app_file.unlink()
        res2 = await client.post(f"/api/projects/{pid}/deliveries/{seq}/restore-file", json={"path": "src/backend/app.py"})
        assert res2.status_code == 200
        assert app_file.read_bytes() == original

        # 非法路径和不存在 seq
        assert (await client.post(f"/api/projects/{pid}/deliveries/{seq}/restore-file", json={"path": "../bad"})).status_code == 403
        assert (await client.post(f"/api/projects/{pid}/deliveries/9999/restore-file", json={"path": "src/backend/app.py"})).status_code == 404


@pytest.mark.asyncio
async def test_report_reconciles_provider_total_tokens_only():
    now = datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)
    async with db_mod.async_session_factory() as db:
        db.add(Project(
            id="rep-total", name="总量对账项目", requirement="测试 total_tokens 对账",
            status=ProjectStatus.COMPLETED, workspace_path="workspace/projects/rep-total",
            config={}, created_at=now, updated_at=now,
        ))
        db.add(Task(id="t-pm", project_id="rep-total", agent_role=AgentRole.PM, title="PM", status=TaskStatus.SUCCESS))
        db.add(AgentRun(
            id="r-1", project_id="rep-total", task_id="t-pm", agent_role=AgentRole.PM,
            status=RunStatus.SUCCESS, prompt_tokens=0, completion_tokens=0, duration_ms=800, started_at=now,
        ))
        db.add(Event(
            project_id="rep-total", task_id="t-pm", run_id="r-1",
            type=AGENT_COMPLETED, payload={"total_tokens": 4321},
        ))
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/projects/rep-total/report")
        assert resp.status_code == 200
        assert "0 / 0 / 4,321" in resp.text

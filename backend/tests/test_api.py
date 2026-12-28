"""API 测试：项目 CRUD + 运行 + 任务列表。"""
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import app.database as db_mod
from app.config import get_settings
from app.models import AgentRole, AgentRun, Base, Event, Project, RunStatus, Task
from app.main import app


@pytest.fixture(autouse=True)
async def setup_test_db(tmp_path, monkeypatch):
    """每个 API 测试使用独立临时 DB（monkeypatch 确保所有引用可见）。"""
    db_url = f"sqlite+aiosqlite:///{tmp_path}/api_test.db"
    new_engine = db_mod.create_async_engine(db_url, echo=False)
    new_factory = db_mod.async_sessionmaker(new_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "engine", new_engine)
    monkeypatch.setattr(db_mod, "async_session_factory", new_factory)
    monkeypatch.setattr(get_settings(), "workspace_root", str(tmp_path / "workspace"))
    async with new_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await new_engine.dispose()


@pytest.mark.asyncio
async def test_health():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_create_project():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/projects", json={
            "name": "班费管理系统",
            "requirement": "支持班级成员、收入、支出、余额统计、账单查询",
        })
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "班费管理系统"
    assert data["status"] == "planning"
    assert data["id"]


@pytest.mark.asyncio
async def test_list_projects():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/projects", json={"name": "P1", "requirement": "req1"})
        await client.post("/api/projects", json={"name": "P2", "requirement": "req2"})
        resp = await client.get("/api/projects")
    assert resp.status_code == 200
    assert len(resp.json()) == 2


@pytest.mark.asyncio
async def test_get_project_detail():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        create_resp = await client.post("/api/projects", json={
            "name": "Test", "requirement": "Test requirement"
        })
        project_id = create_resp.json()["id"]
        resp = await client.get(f"/api/projects/{project_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == project_id
    assert len(data["tasks"]) == 1
    assert data["tasks"][0]["agent_role"] == "pm"


@pytest.mark.asyncio
async def test_list_tasks():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        create_resp = await client.post("/api/projects", json={
            "name": "Test", "requirement": "Test requirement"
        })
        project_id = create_resp.json()["id"]
        resp = await client.get(f"/api/projects/{project_id}/tasks")
    assert resp.status_code == 200
    tasks = resp.json()
    assert len(tasks) == 1
    assert tasks[0]["status"] == "pending"


@pytest.mark.asyncio
async def test_attempts_scoped_to_project_start_and_bounded_before_pagination():
    async with db_mod.async_session_factory() as db:
        for pid in ("p1", "p2"):
            db.add(Project(id=pid, name=pid, workspace_path=pid))
        db.add(Task(id="shared", project_id="p1", agent_role=AgentRole.PM, title="同一任务"))
        await db.flush()
        for key in ("a", "b", "c", "d", "e", "legacy"):
            db.add(AgentRun(id=key, task_id="shared", project_id="p1", agent_role=AgentRole.PM,
                            started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                            status=RunStatus.SUCCESS if key == "c" else RunStatus.FAILED))
        # All events have legacy seq=0. ID, not wall time, defines the replay order.
        for i, (kind, attempt) in enumerate([
            ("project_started", None), ("agent_started", "a"), ("project_started", None),
            ("agent_started", "b"), ("agent_started", "c"), ("project_failed", None),
            ("agent_started", "d"), ("project_started", None), ("agent_started", "e"),
        ], 1):
            db.add(Event(id=i, project_id="p2" if i == 3 else "p1", type=kind, run_id=attempt))
        await db.commit()

    url = "/api/projects/p1/runs"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(url)).json()["total"] == 6
        page = (await client.get(url, params={"start_seq": 1})).raise_for_status().json()
        assert [row["id"] for row in page["items"]] == ["c", "b", "a"]
        filtered = {"start_seq": 1, "task_id": "shared", "status": "failed", "offset": 1, "limit": 1}
        assert (await client.get(url, params=filtered)).json() == {"total": 2, "items": page["items"][2:]}
        active = (await client.get(url, params={"start_seq": 8})).raise_for_status().json()
        assert [row["id"] for row in active["items"]] == ["e"]
        for seq in (2, 3, 6, 999):
            assert (await client.get(url, params={"start_seq": seq})).status_code == 404
        for seq in (0, -1, 2**31, "bad"):
            assert (await client.get(url, params={"start_seq": seq})).status_code == 422


@pytest.mark.asyncio
async def test_project_runs_page_and_task_filter():
    async with db_mod.async_session_factory() as db:
        for project_id, task_ids in [("p1", ["t1", "t2"]), ("p2", ["t3"])]:
            db.add(Project(id=project_id, name=project_id, workspace_path=project_id))
            for task_id in task_ids:
                db.add(Task(id=task_id, project_id=project_id, agent_role=AgentRole.PM, title=task_id))
        await db.flush()
        for run_id, project_id, task_id, day in [
            ("z", "p1", "t1", 1), ("a", "p1", "t2", 2),
            ("b", "p1", "t1", 2), ("c", "p2", "t3", 3),
        ]:
            db.add(AgentRun(
                id=run_id, project_id=project_id, task_id=task_id, agent_role=AgentRole.PM,
                started_at=datetime(2026, 1, day, tzinfo=timezone.utc),
                status=RunStatus.TIMEOUT, error="timed out", duration_ms=1200,
                model="test-model", prompt_tokens=10, completion_tokens=5,
            ))
        await db.commit()

    url = "/api/projects/p1/runs"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        page = (await client.get(url)).json()
        assert page["total"] == 3
        assert [run["id"] for run in page["items"]] == ["b", "a", "z"]
        assert page["items"][0]["status"] == "timeout"
        assert page["items"][0]["duration_ms"] == 1200
        assert (await client.get(url, params={"limit": 1, "offset": 1})).json() == {
            "total": 3, "items": page["items"][1:2],
        }
        assert (await client.get(url, params={"task_id": "t1"})).json() == {
            "total": 2, "items": page["items"][::2],
        }
        assert (await client.get(url, params={"task_id": "t3"})).json() == {"total": 0, "items": []}
        assert (await client.get("/api/projects/absent/runs")).status_code == 404
        for params in [{"limit": 0}, {"limit": 101}, {"offset": -1}]:
            assert (await client.get(url, params=params)).status_code == 422


@pytest.mark.asyncio
async def test_run_duration_order_applies_to_filtered_records_before_paging():
    async with db_mod.async_session_factory() as db:
        db.add(Project(id="p1", name="demo", workspace_path="p1"))
        for task in ("A", "B"):
            db.add(Task(id=task, project_id="p1", agent_role=AgentRole.PM, title=task))
        await db.flush()
        db.add(Event(id=1, project_id="p1", type="project_started"))
        for i, (key, task, status, day, ms) in enumerate([
            ("old", "A", RunStatus.FAILED, 1, 90000),
            ("tie1", "A", RunStatus.FAILED, 2, 6000),
            ("tie2", "A", RunStatus.FAILED, 2, 6000),
            ("newer", "A", RunStatus.FAILED, 3, 6000),
            ("zero", "A", RunStatus.SUCCESS, 4, 0),
            ("live", "A", RunStatus.RUNNING, 5, 500000),
            ("other", "B", RunStatus.TIMEOUT, 6, 100000),
            ("next", "A", RunStatus.FAILED, 7, 200000),
        ], 2):
            db.add(AgentRun(id=key, project_id="p1", task_id=task, agent_role=AgentRole.PM,
                            started_at=datetime(2026, 1, day, tzinfo=timezone.utc),
                            status=status, duration_ms=ms))
            if key == "next":
                db.add(Event(id=i, project_id="p1", type="project_started"))
            db.add(Event(id=i + 1 if key == "next" else i, project_id="p1", type="agent_started", run_id=key))
        await db.commit()

    url = "/api/projects/p1/runs"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def ids(**params):
            page = (await client.get(url, params=params)).raise_for_status().json()
            return page["total"], [row["id"] for row in page["items"]]

        assert await ids(sort="latest") == await ids()
        assert await ids(sort="duration", start_seq=1) == (7, [
            "other", "old", "newer", "tie2", "tie1", "zero", "live",
        ])
        filters = dict(sort="duration", start_seq=1, task_id="A", status="failed", limit=2)
        assert await ids(**filters) == (4, ["old", "newer"])
        assert await ids(**filters, offset=2) == (4, ["tie2", "tie1"])
        assert await ids(sort="duration", limit=1) == (8, ["next"])
        assert (await client.get(url, params={"sort": "invalid"})).status_code == 422


@pytest.mark.asyncio
async def test_create_project_validation():
    """name 和 requirement 不能为空。"""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp1 = await client.post("/api/projects", json={"name": "", "requirement": "req"})
        assert resp1.status_code == 422

        resp2 = await client.post("/api/projects", json={"name": "test", "requirement": ""})
        assert resp2.status_code == 422


@pytest.mark.asyncio
async def test_get_nonexistent_project():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/projects/nonexistent")).status_code == 404
        assert (await client.get("/api/projects/nonexistent/tasks")).status_code == 404
        assert (await client.get("/api/projects/nonexistent/events")).status_code == 404


@pytest.mark.asyncio
async def test_workspace_filter_groups_only_relevant_stages_before_pagination():
    from app.models import ProjectStatus, TaskStatus

    async with db_mod.async_session_factory() as db:
        for key, status in [("a", ProjectStatus.CODING), ("b", ProjectStatus.TESTING),
                            ("c", ProjectStatus.FAILED), ("d", ProjectStatus.COMPLETED)]:
            db.add(Project(id=key, name=key, status=status, workspace_path="/private/path"))
        await db.flush()
        for key, role, state in [
            ("a", "frontend", "running"), ("a", "backend", "retrying"), ("a", "backend", "retrying"),
            ("a", "test", "failed"), ("b", "test", "running"), ("b", "frontend", "success"),
            ("c", "test", "failed"), ("c", "git", "blocked"), ("d", "test", "failed"),
        ]:
            db.add(Task(project_id=key, agent_role=AgentRole(role), status=TaskStatus(state),
                        title="private title", error="private error", output_data={"private": True}))
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def search(category, stage):
            response = await client.post("/api/projects/search", json={
                "category": category, "stage": stage, "limit": 1, "page": 2, "sort": "name"})
            assert response.status_code == 200 and "private" not in response.text
            data = response.json()
            assert (data["page"], data["matched"], data["total"], data["active"]) == (1, 1, 4, 2)
            return data["items"][0]

        current = await search("active", "backend")
        assert current["id"] == "a" and current["task_count"] == 4
        assert sorted(current["stages"], key=lambda s: s["role"]) == [
            {"role": "backend", "status": "retrying", "count": 2},
            {"role": "frontend", "status": "running", "count": 1},
        ]
        assert (await search("active", "test"))["id"] == "b"
        failed = await search("failed", "test")
        assert failed["id"] == "c" and failed["blocked_tasks"] == 1
        assert failed["stages"] == [{"role": "test", "status": "failed", "count": 1}]
        for body in ({"stage": "test"}, {"category": "active", "stage": "invalid"}):
            assert (await client.post("/api/projects/search", json=body)).status_code == 422


@pytest.mark.asyncio
async def test_workspace_search_summaries_and_paging():
    from app.models import ProjectStatus, TaskStatus

    url = "/api/projects/search"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def search(**params):
            resp = await client.post(url, json=params)
            assert resp.status_code == 200, resp.text
            return resp.json()

        assert await search(page=9) == dict(total=0, matched=0, page=1, active=0, completed=0, failed=0, items=[])
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        async with db_mod.async_session_factory() as db:
            for i, status in enumerate(ProjectStatus):
                db.add(Project(
                    id=str(i), name=f"App {8-i}", status=status, workspace_path="/private/path",
                    config={"secret": "should not leak"}, created_at=now, updated_at=now,
                    requirement="库" * 200 + ("sku%_/" if i == 1 else "sku00/"),
                ))
            await db.flush()
            for status in (TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.PENDING):
                db.add(Task(project_id="1", status=status, agent_role=AgentRole.PM, title=status.value))
            await db.commit()

        first = await search(query="  aPP  ", limit=3)
        assert (first["total"], first["matched"], first["completed"], first["failed"], first["active"]) == (8, 8, 1, 1, 4)
        assert [item["id"] for item in first["items"]] == ["0", "1", "2"]
        assert first["items"][0]["task_count"] == 0
        item = first["items"][1]
        assert item["created_at"].endswith("Z") and item["updated_at"].endswith("Z")
        assert item["requirement"] == "库" * 160
        assert set(item) == {"id", "name", "created_at", "updated_at", "requirement", "status",
                             "task_count", "completed_tasks", "stages", "blocked_tasks"}
        assert not item["stages"] and item["blocked_tasks"] == 0
        assert (item["task_count"], item["completed_tasks"]) == (3, 1)
        last = await search(page=999, limit=3)
        assert last["page"] == 3 and [p["id"] for p in last["items"]] == ["6", "7"]
        assert (await search(sort="name"))["items"][0]["name"] == "App 1"
        assert (await search(category="active"))["matched"] == 4
        assert (await search(query="SKU", scope="name"))["items"] == []
        result = await search(category="active", query="SKU%_/")
        assert result["matched"] == 1 and result["items"] == [item]
        excerpt = await search(category="active", query="SKU%_/", include_match=True)
        assert excerpt["items"] == [{**item, "match_excerpt": "库" * 24 + "sku%_/"}]
        assert (await search(query="APP", include_match=True, limit=3)) == first
        assert all("match_excerpt" not in row for row in (await search(query="库", include_match=True))["items"])
        assert result["active"] == 4 and result["total"] == 8
        assert (await search(category="failed", query="SKU%_/"))["matched"] == 0
        assert len((await client.get("/api/projects")).json()) == 8


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"page": 0}, {"limit": 51}, {"limit": True}, {"query": "x" * 256}, {"query": "a\0b"},
    {"sort": "other"}, {"category": "unknown"}, {"scope": "config"}, {"include_match": 1},
])
async def test_workspace_rejects_invalid_search(body):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/api/projects/search", json=body)).status_code == 422


@pytest.mark.asyncio
async def test_run_status_filter_applies_before_count_and_pagination():
    async with db_mod.async_session_factory() as db:
        for project_id, task_ids in [("p1", ["a", "b"]), ("p2", ["c"])]:
            db.add(Project(id=project_id, name=project_id, workspace_path=project_id))
            for task_id in task_ids:
                db.add(Task(id=task_id, project_id=project_id, agent_role=AgentRole.PM, title=task_id))
        await db.flush()
        for day, (task_id, status) in enumerate([
            ("a", RunStatus.FAILED), ("a", RunStatus.TIMEOUT), ("b", RunStatus.FAILED),
            ("a", RunStatus.SUCCESS), ("a", RunStatus.FAILED), ("c", RunStatus.FAILED),
            ("a", RunStatus.CANCELLED), ("a", RunStatus.RUNNING),
        ], start=1):
            db.add(AgentRun(
                id=str(day), task_id=task_id, project_id="p2" if task_id == "c" else "p1",
                agent_role=AgentRole.PM, status=status, started_at=datetime(2026, 1, day, tzinfo=timezone.utc),
            ))
        await db.commit()

    url = "/api/projects/p1/runs"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for status, expected in [
            ("failed", ["5", "3", "1"]), ("timeout", ["2"]), ("success", ["4"]),
            ("cancelled", ["7"]), ("running", ["8"]),
        ]:
            page = (await client.get(url, params={"status": status})).raise_for_status().json()
            assert page["total"] == len(expected)
            assert [run["id"] for run in page["items"]] == expected
        params = {"status": "failed", "task_id": "a", "limit": 1, "offset": 1}
        page = (await client.get(url, params=params)).raise_for_status().json()
        assert page["total"] == 2
        assert [run["id"] for run in page["items"]] == ["1"]
        assert (await client.get(url, params={**params, "offset": 2})).json() == {"total": 2, "items": []}
        assert (await client.get(url, params={"status": "timeout", "task_id": "b"})).json() == {"total": 0, "items": []}
        assert (await client.get(url, params={"status": "pending"})).status_code == 422

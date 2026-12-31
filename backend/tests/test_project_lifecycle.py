import asyncio

from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import config, database
from app.agents import AgentResult, BaseAgent, ScriptedAgent
from app.agents import registry as registry_module
from app.config import get_settings
from app.main import app
from app.models import (
    AgentRole, AgentRun, Event as StoredEvent, Project, ProjectCreation, ProjectStatus,
    RunStatus, Task, TaskDependency, TaskStatus,
)
from app.orchestrator import AgentRegistry
from app.services.event_bus import event_bus
import app.services.event_bus as events_module


@pytest.fixture
def isolated_project_db(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/new/data/review.db")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(
        database, "async_session_factory", async_sessionmaker(engine, expire_on_commit=False),
    )
    monkeypatch.setattr(get_settings(), "workspace_root", str(tmp_path / "projects-root"))
    monkeypatch.setattr(get_settings(), "task_max_retries", 0)
    active_registry = AgentRegistry()
    monkeypatch.setattr(registry_module, "_registry", active_registry)
    yield active_registry
    asyncio.run(engine.dispose())


@pytest.fixture
async def client(isolated_project_db):
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http


async def project_path(client):
    response = await client.post("/api/projects", json={"name": "fixture", "requirement": "fixture"})
    assert response.status_code == 201, response.text
    return f"/api/projects/{response.json()['id']}"


async def test_concurrent_project_create_and_lost_response_reuse_one_workspace(client):
    headers = {"Idempotency-Key": "a" * 32}
    payload = {"name": "订单", "requirement": "保留首份需求", "config": {"a": 1, "b": 2}}

    async def submit(body):
        return await client.post("/api/projects", headers=headers, json=body)

    responses = await asyncio.gather(*(submit(payload) for _ in range(4)))
    assert [r.status_code for r in responses] == [201] * 4
    assert len({r.json()["id"] for r in responses}) == 1
    path = "/api/projects/" + responses[0].json()["id"]
    assert (await client.patch(path, json={"name": "更新名称"})).status_code == 200
    # A new session must find the original receipt, even after a later edit.
    await database.engine.dispose()
    replay = await submit({**payload, "config": {"b": 2, "a": 1}})
    assert replay.status_code == 201 and replay.json()["name"] == "更新名称"
    assert (await submit({**payload, "requirement": "另一笔"})).status_code == 409
    assert len((await client.get(path + "/tasks")).json()) == 1
    assert len((await client.get(path + "/events")).json()) == 1
    assert len((await client.get("/api/projects")).json()) == 1
    assert (await client.delete(path)).status_code == 200
    async with database.async_session_factory() as db:
        assert await db.get(ProjectCreation, headers["Idempotency-Key"]) is None


async def test_existing_database_adds_receipts_without_changing_old_projects(client):
    path = await project_path(client)
    original = (await client.get(path)).json()
    events = (await client.get(path + "/events")).json()
    # Match a pre-upgrade file in this test's temporary SQLite database.
    async with database.engine.begin() as conn:
        await conn.run_sync(ProjectCreation.__table__.drop)
    await database.engine.dispose()
    await database.init_db()
    await database.init_db()
    assert (await client.get(path)).json() == original
    assert (await client.get(path + "/events")).json() == events
    headers = {"Idempotency-Key": "c" * 32}
    payload = {"name": "新项目", "requirement": "升级后创建"}
    first = await client.post("/api/projects", headers=headers, json=payload)
    second = await client.post("/api/projects", headers=headers, json=payload)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"] != original["id"]
    assert len((await client.get("/api/projects")).json()) == 2


async def test_workbench_detail_avoids_reloading_task_inputs(client):
    requirement = ("验收退款、拆单和库存回滚。\n" * 2000).strip()
    created = await client.post("/api/projects", json={"name": "长需求", "requirement": requirement})
    project_id = created.json()["id"]
    path = "/api/projects/" + project_id
    async with database.async_session_factory() as db:
        for role in (AgentRole.ARCHITECT, AgentRole.BACKEND, AgentRole.FRONTEND, AgentRole.TEST, AgentRole.REVIEW, AgentRole.GIT):
            db.add(Task(
                project_id=project_id, title=role.value, agent_role=role,
                input_data={"requirement": requirement}, output_data={"detail": "核验结果"},
            ))
        await db.commit()
    full = await client.get(path)
    assert all(task["input_data"]["requirement"] == requirement for task in full.json()["tasks"])
    light = await client.get(path, params={"include_inputs": False})
    expected = full.json()
    for task in expected["tasks"]:
        task["input_data"] = None
    assert light.json() == expected
    assert light.headers["cache-control"] == "no-store"
    assert len(light.content) < len(full.content) // 4
    assert (await client.get(path + "/tasks")).json() == full.json()["tasks"]
    print(f"project detail bytes: {len(full.content)} -> {len(light.content)}")


async def test_private_api_responses_are_not_cacheable_including_errors(client):
    path = await project_path(client)
    for endpoint in ("/api/projects", path, path + "/tasks", path + "/events", path + "/metrics",
                     path + "/runs", "/api/skills", "/api/system/config", "/api/projects/missing"):
        response = await client.get(endpoint)
        assert response.status_code == (404 if endpoint.endswith("/missing") else 200)
        assert response.headers.get("cache-control") == "no-store", endpoint
        assert response.headers.get("x-content-type-options") == "nosniff", endpoint


async def test_failed_creation_does_not_consume_retry_key(client, fault_terminal_event):
    payload = {"name": "retry", "requirement": "create"}
    for key in ["invalid", "f" * 33]:
        r = await client.post("/api/projects", headers={"Idempotency-Key": key}, json=payload)
        assert r.status_code == 422
    headers = {"Idempotency-Key": "b" * 32}
    fault_terminal_event.add("project_created")
    assert (await client.post("/api/projects", headers=headers, json=payload)).status_code == 503
    fault_terminal_event.clear()
    assert (await client.post("/api/projects", headers=headers, json=payload)).status_code == 201
    assert (await client.post("/api/projects", json=payload)).status_code == 201
    assert len((await client.get("/api/projects")).json()) == 2


async def test_compose_does_not_advertise_unreachable_preview_ports(client, monkeypatch):
    monkeypatch.setattr(config, "IN_COMPOSE", True)
    path = await project_path(client)
    status = (await client.get(path + "/preview/status")).json()
    assert not status["running"] and status["available_modes"] == []
    assert "Compose" in status["disabled_reason"]
    denied = await client.post(path + "/preview/start")
    assert denied.status_code == 409 and denied.json()["detail"] == status["disabled_reason"]


async def wait_for_status(client, path, expected):
    async with asyncio.timeout(3):
        while True:
            project = (await client.get(path)).json()
            if project["status"] == expected:
                return project
            await asyncio.sleep(0.02)


class PausedPM(BaseAgent):
    role = AgentRole.PM

    def __init__(self):
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()

    async def run(self, ctx):
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped.set()


@pytest.fixture
def fault_terminal_event(monkeypatch):
    blocked = set()
    original = events_module.store_project_event

    async def store(db, event):
        seq = await original(db, event)
        if event.type in blocked:
            raise RuntimeError("injected event storage failure after flush")
        return seq

    monkeypatch.setattr(events_module, "store_project_event", store)
    return blocked


async def test_failed_creation_event_leaves_no_project_or_workspace(client, fault_terminal_event):
    from pathlib import Path

    fault_terminal_event.add("project_created")
    result = await client.post("/api/projects", json={"name": "fixture", "requirement": "fixture"})
    assert result.status_code == 503
    assert (await client.get("/api/projects")).json() == []
    assert not list((Path(get_settings().workspace_root) / "projects").iterdir())
    async with database.async_session_factory() as db:
        assert await db.scalar(select(Task.id)) is None
        assert await db.scalar(select(StoredEvent.id)) is None


async def test_slow_preview_cleanup_does_not_block_other_projects(client, isolated_project_db, monkeypatch):
    from app.services.preview_runner import preview_runner

    path, other = await project_path(client), await project_path(client)
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_stop(project_id):
        entered.set()
        await release.wait()

    monkeypatch.setattr(preview_runner, "stop", slow_stop)
    isolated_project_db.register(ScriptedAgent(AgentRole.PM))
    start = asyncio.create_task(client.post(path + "/run"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert (await client.patch(path, json={"name": "busy"})).status_code == 409
        edit = await asyncio.wait_for(client.patch(other, json={"name": "available"}), timeout=1)
        assert edit.status_code == 200
    finally:
        release.set()
        assert (await start).status_code == 200
    await wait_for_status(client, path, "completed")


async def test_worker_cancellation_without_project_cancel_is_a_failure(client, isolated_project_db):
    class InterruptedPM(BaseAgent):
        role = AgentRole.PM

        async def run(self, ctx):
            raise asyncio.CancelledError

    isolated_project_db.register(InterruptedPM())
    path = await project_path(client)
    assert (await client.post(path + "/run")).status_code == 200
    _, run = app.state.project_runs[path.rsplit("/", 1)[1]]
    assert await asyncio.wait_for(asyncio.shield(run), timeout=1) == ProjectStatus.FAILED
    task = (await client.get(path)).json()["tasks"][0]
    assert task["status"] == "failed" and task["error"]
    assert (await client.get(path + "/runs")).json()["items"][0]["status"] == "failed"


async def test_cancel_unstarted_rolls_back_status_and_events(client, fault_terminal_event):
    path = await project_path(client)
    initial_events = (await client.get(path + "/events")).json()
    fault_terminal_event.add("project_cancelled")
    response = await client.post(path + "/cancel")
    assert response.status_code == 503
    project = (await client.get(path)).json()
    assert project["status"] == "planning"
    assert project["tasks"][0]["status"] == "pending"
    assert (await client.get(path + "/events")).json() == initial_events

    fault_terminal_event.clear()
    async with asyncio.timeout(3):
        results = await asyncio.gather(*(client.post(path + "/cancel") for _ in range(3)))
    assert [response.status_code for response in results] == [200, 200, 200]
    history = (await client.get(path + "/events")).json()
    assert [event["type"] for event in history] == ["project_created", "task_cancelled", "project_cancelled"]


async def test_cancel_from_an_old_window_cannot_stop_a_new_run(client, isolated_project_db):
    path = await project_path(client)
    first = PausedPM()
    isolated_project_db.register(first)
    assert (await client.post(path + "/run")).status_code == 200
    await asyncio.wait_for(first.started.wait(), 2)
    old = {"expected_updated_at": (await client.get(path)).json()["updated_at"]}
    for _ in range(2):
        assert (await client.post(path + "/cancel", params=old)).status_code == 200

    second = PausedPM()
    isolated_project_db.register(second)
    assert (await client.post(path + "/run")).status_code == 200
    await asyncio.wait_for(second.started.wait(), 2)
    current = {"expected_updated_at": (await client.get(path)).json()["updated_at"]}
    assert (await client.post(path + "/cancel", params=old)).status_code == 409
    assert not second.stopped.is_set()
    assert (await client.post(path + "/cancel", params=current)).status_code == 200
    assert second.stopped.is_set()


async def test_duplicate_run_and_cancellation(client, isolated_project_db):
    agent = PausedPM()
    isolated_project_db.register(agent)
    path = await project_path(client)
    responses = await asyncio.gather(*(client.post(path + "/run") for _ in range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    await asyncio.wait_for(agent.started.wait(), timeout=2)

    project = (await client.get(path)).json()
    assert project["status"] == "architecting"
    assert project["tasks"][0]["status"] == "running"

    response = await client.post(path + "/cancel")
    assert response.status_code == 200
    assert agent.stopped.is_set()
    project = (await client.get(path)).json()
    assert project["status"] == "cancelled"
    assert project["tasks"][0]["status"] == "cancelled"
    async with database.async_session_factory() as db:
        runs = list(await db.scalars(select(AgentRun)))
        assert [run.status for run in runs] == [RunStatus.CANCELLED]

    history = (await client.get(path + "/events")).json()
    assert history[-1]["type"] == "project_cancelled"
    assert "project_completed" not in {event["type"] for event in history}


async def test_cancel_running_failure_stops_worker_and_can_retry(client, isolated_project_db, fault_terminal_event):
    agent = PausedPM()
    isolated_project_db.register(agent)
    path = await project_path(client)
    assert (await client.post(path + "/run")).status_code == 200
    await asyncio.wait_for(agent.started.wait(), timeout=2)
    fault_terminal_event.add("project_cancelled")
    assert (await client.post(path + "/cancel")).status_code == 503
    assert agent.stopped.is_set()
    project = (await client.get(path)).json()
    assert project["status"] == "architecting"
    assert project["tasks"][0]["status"] == "running"
    assert not any(event["type"].endswith("_cancelled") for event in (await client.get(path + "/events")).json())

    fault_terminal_event.clear()
    async with asyncio.timeout(3):
        assert (await client.post(path + "/cancel")).status_code == 200
    project = (await client.get(path)).json()
    assert project["status"] == "cancelled"
    assert project["tasks"][0]["status"] == "cancelled"
    async with database.async_session_factory() as db:
        assert await db.scalar(select(AgentRun.status)) == RunStatus.CANCELLED
    assert (await client.post(path + "/cancel")).status_code == 200
    history = (await client.get(path + "/events")).json()
    assert [event["type"] for event in history if event["type"].endswith("_cancelled")] == [
        "task_cancelled", "project_cancelled",
    ]


@pytest.mark.parametrize("kind", ["project_completed", "project_failed"])
async def test_unsaved_terminal_transition_recovers_on_restart(isolated_project_db, fault_terminal_event, kind):
    agent = ScriptedAgent(AgentRole.PM, {"behavior": "fail" if kind == "project_failed" else "success"})
    isolated_project_db.register(agent)
    fault_terminal_event.add(kind)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            path = await project_path(http)
            project_id = path.rsplit("/", 1)[1]
            assert (await http.post(path + "/run")).status_code == 200
            _, run = app.state.project_runs[project_id]
            assert await asyncio.wait_for(run, timeout=3) is None
            assert (await http.get(path)).json()["status"] == "architecting"
            history = (await http.get(path + "/events")).json()
            assert kind not in {event["type"] for event in history}

    fault_terminal_event.clear()
    for _ in range(2):
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
                assert (await http.get(path)).json()["status"] == "failed"
                saved = (await http.get(path + "/events")).json()
                assert saved[:-1] == history
                assert saved[-1]["type"] == "project_failed"
                assert saved[-1]["payload"]["final_status"] == "failed"


async def test_terminal_notifications_see_committed_state_without_nested_sqlite_write(client):
    path = await project_path(client)
    project_id = path.rsplit("/", 1)[1]
    seen = []

    async def subscriber(event):
        if event.type != "project_cancelled":
            return
        project = (await client.get(path)).json()
        history = (await client.get(path + "/events")).json()
        seen.append((project["status"], history[-1]["seq"]))
        await event_bus.emit(events_module.Event(type="observer_seen", project_id=project_id))

    event_bus.subscribe(subscriber)
    try:
        async with asyncio.timeout(3):
            assert (await client.post(path + "/cancel")).status_code == 200
    finally:
        event_bus.unsubscribe(subscriber)
    history = (await client.get(path + "/events")).json()
    assert seen == [("cancelled", history[-2]["seq"])]
    assert history[-1]["type"] == "observer_seen"


async def test_terminal_transaction_serializes_with_normal_event_write(client, monkeypatch):
    path = await project_path(client)
    project_id = path.rsplit("/", 1)[1]
    flushed, release = asyncio.Event(), asyncio.Event()
    original = events_module.store_project_event

    async def pause_before_commit(db, event):
        seq = await original(db, event)
        if event.type == "project_cancelled":
            flushed.set()
            await release.wait()
        return seq

    monkeypatch.setattr(events_module, "store_project_event", pause_before_commit)
    cancel = asyncio.create_task(client.post(path + "/cancel"))
    concurrent_event = None
    try:
        await asyncio.wait_for(flushed.wait(), timeout=2)
        concurrent_event = asyncio.create_task(event_bus.emit(events_module.Event(
            type="concurrent_event", project_id=project_id,
        )))
        assert (await client.get(path)).json()["status"] == "planning"
        assert [event["type"] for event in (await client.get(path + "/events")).json()] == ["project_created"]
        assert not concurrent_event.done()
    finally:
        release.set()
        pending = [cancel] if concurrent_event is None else [cancel, concurrent_event]
        response, *_ = await asyncio.wait_for(asyncio.gather(*pending), timeout=3)
    assert response.status_code == 200
    assert [event["type"] for event in (await client.get(path + "/events")).json()] == [
        "project_created", "task_cancelled", "project_cancelled", "concurrent_event",
    ]


@pytest.mark.parametrize("action", ["run", "iterate"])
async def test_failed_project_rerun_preserves_completed_tasks(client, isolated_project_db, action):
    pm = ScriptedAgent(AgentRole.PM, {"output": {"tasks": [
        {"role": "architect", "depends_on": ["pm"]},
        {"role": "backend", "depends_on": ["architect"]},
        {"role": "frontend", "depends_on": ["architect"]},
        {"role": "test", "depends_on": ["backend", "frontend"]},
        {"role": "review", "depends_on": ["test"]},
        {"role": "git", "depends_on": ["review"]},
    ]}})
    architect = ScriptedAgent(AgentRole.ARCHITECT, {"behavior": "fail"})
    backend = ScriptedAgent(AgentRole.BACKEND)
    remaining_roles = [AgentRole.FRONTEND, AgentRole.TEST, AgentRole.REVIEW, AgentRole.GIT]
    for agent in [pm, architect, backend, *(ScriptedAgent(role) for role in remaining_roles)]:
        isolated_project_db.register(agent)
    path = await project_path(client)

    assert (await client.post(path + "/run")).status_code == 200
    project = await wait_for_status(client, path, "failed")
    tasks = {task["agent_role"]: task for task in project["tasks"]}
    assert {role: task["status"] for role, task in tasks.items()} == {
        "pm": "success", "architect": "failed", "backend": "blocked",
        "frontend": "blocked", "test": "blocked", "review": "blocked", "git": "blocked",
    }
    assert all(len(task["id"]) == 32 for task in tasks.values())
    run = app.state.project_runs.get(project["id"])
    if run is not None:
        await asyncio.wait_for(asyncio.shield(run[1]), timeout=3)
    history = (await client.get(path + "/events")).json()
    blocked_events = {event["task_id"]: event for event in history if event["type"] == "task_blocked"}
    assert set(blocked_events) == {task["id"] for task in tasks.values() if task["status"] == "blocked"}
    blocked = blocked_events[tasks["backend"]["id"]]
    suffix = (await client.get(path + f"/events?after_seq={blocked['seq']}")).json()
    assert suffix == history[history.index(blocked):]

    architect = ScriptedAgent(AgentRole.ARCHITECT)
    isolated_project_db.register(architect)
    assert (await client.post(path + "/" + action, json={"feedback": "修复架构"})).status_code == 200
    project = await wait_for_status(client, path, "completed")
    assert (pm.run_count, architect.run_count, backend.run_count) == (1, 1, 1)
    assert all(task["status"] == "success" and task["error"] is None for task in project["tasks"])
    assert {task["id"] for task in project["tasks"]} == {task["id"] for task in tasks.values()}


async def test_rerun_restores_legacy_pm_plan_with_role_placeholders(client, isolated_project_db):
    path = await project_path(client)
    project_id = path.rsplit("/", 1)[1]
    legacy_plan = {"tasks": [
        {"role": "architect"},
        {"role": "backend", "depends_on": ["architect_task_id_placeholder"]},
    ]}
    async with database.async_session_factory() as db:
        project = await db.get(Project, project_id)
        project.status = ProjectStatus.FAILED
        pm = await db.scalar(select(Task).where(Task.project_id == project_id))
        pm.status = TaskStatus.SUCCESS
        pm.output_data = legacy_plan
        await db.commit()

    isolated_project_db.register(ScriptedAgent(AgentRole.ARCHITECT))
    isolated_project_db.register(ScriptedAgent(AgentRole.BACKEND))
    assert (await client.post(path + "/run")).status_code == 200
    completed = await wait_for_status(client, path, "completed")
    tasks = {task["agent_role"]: task for task in completed["tasks"]}
    assert tasks["pm"]["output_data"] == legacy_plan
    assert tasks["architect"]["dependency_ids"] == [tasks["pm"]["id"]]
    assert tasks["backend"]["dependency_ids"] == [tasks["architect"]["id"]]


async def test_startup_recovers_interrupted_project_and_allows_rerun(isolated_project_db):
    # Seed the committed state a killed backend leaves behind.
    await database.init_db()
    async with database.async_session_factory() as db:
        workspace = get_settings().workspace_root
        interrupted = Project(name="interrupted", workspace_path=workspace, status=ProjectStatus.CODING)
        unstarted = Project(name="unstarted", workspace_path=workspace)
        completed = Project(name="completed", workspace_path=workspace, status=ProjectStatus.COMPLETED)
        db.add_all([interrupted, unstarted, completed])
        await db.flush()
        project_id = interrupted.id
        pm_output = {"project_name": "interrupted"}
        pm = Task(
            project_id=project_id, agent_role=AgentRole.PM, title="plan",
            status=TaskStatus.SUCCESS, output_data=pm_output,
        )
        backend = Task(
            project_id=project_id, agent_role=AgentRole.BACKEND, title="build",
            status=TaskStatus.RUNNING,
        )
        review = Task(project_id=project_id, agent_role=AgentRole.REVIEW, title="review")
        db.add_all([pm, backend, review])
        await db.flush()
        pm_id, backend_id, review_id = pm.id, backend.id, review.id
        started_event = StoredEvent(project_id=project_id, type="project_started")
        db.add_all([
            TaskDependency(task_id=backend_id, depends_on_id=pm_id),
            TaskDependency(task_id=review_id, depends_on_id=backend_id),
            AgentRun(project_id=project_id, task_id=pm_id, agent_role=AgentRole.PM, status=RunStatus.SUCCESS),
            AgentRun(project_id=project_id, task_id=backend_id, agent_role=AgentRole.BACKEND),
            started_event,
        ])
        await db.commit()
        started_seq = started_event.id

    path = f"/api/projects/{project_id}"
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            recovered = (await http.get(path)).json()
            assert recovered["status"] == "failed"
            tasks = {task["id"]: task for task in recovered["tasks"]}
            assert tasks[pm_id]["status"] == "success"
            assert tasks[pm_id]["output_data"] == pm_output
            assert tasks[backend_id]["status"] == "failed"
            assert tasks[review_id]["status"] == "blocked"
            assert tasks[backend_id]["error"] and tasks[backend_id]["finished_at"]
            assert tasks[review_id]["dependency_ids"] == [backend_id]
            for project, status in [(unstarted, "planning"), (completed, "completed")]:
                assert (await http.get(f"/api/projects/{project.id}")).json()["status"] == status
            history = (await http.get(f"{path}/events", params={"after_seq": started_seq + 1})).json()
            assert len(history) == 1
            assert history[0]["type"] == "project_failed"
            assert history[0]["payload"]["reason"] == tasks[backend_id]["error"]

        async with database.async_session_factory() as db:
            runs = {run.task_id: run for run in await db.scalars(select(AgentRun))}
            assert runs[pm_id].status == RunStatus.SUCCESS
            assert runs[backend_id].status == RunStatus.FAILED
            assert runs[backend_id].finished_at and runs[backend_id].error

    build_agent = ScriptedAgent(AgentRole.BACKEND)
    review_agent = ScriptedAgent(AgentRole.REVIEW)
    isolated_project_db.register(build_agent)
    isolated_project_db.register(review_agent)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            assert (await http.get(f"{path}/events", params={"after_seq": started_seq + 1})).json() == history
            assert (await http.post(f"{path}/run")).status_code == 200
            finished = await wait_for_status(http, path, "completed")
            assert {task["id"] for task in finished["tasks"]} == {pm_id, backend_id, review_id}
            assert all(task["status"] == "success" for task in finished["tasks"])
            assert (build_agent.run_count, review_agent.run_count) == (1, 1)


async def test_task_timeout_does_not_report_completion(client, isolated_project_db, monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_timeout_seconds", 0.1)
    agent = PausedPM()
    isolated_project_db.register(agent)
    path = await project_path(client)
    assert (await client.post(path + "/run")).status_code == 200
    project = await wait_for_status(client, path, "failed")
    assert agent.stopped.is_set()
    assert project["tasks"][0]["error"] == "agent timeout"
    async with database.async_session_factory() as db:
        assert (await db.scalar(select(AgentRun.status))) == RunStatus.TIMEOUT


def test_websocket_replays_old_rows_and_unsubscribes(isolated_project_db):
    before = len(event_bus._subscribers)
    with TestClient(app) as client:
        first = client.post("/api/projects", json={"name": "fixture", "requirement": "old project"})
        assert first.status_code == 201
        project_id = first.json()["id"]
        for invalid in (-1, 2**63):
            assert client.get(f"/api/projects/{project_id}/events?after_seq={invalid}").status_code == 422

        async def insert_legacy_event():
            async with database.async_session_factory() as db:
                event = StoredEvent(project_id=project_id, type="legacy", seq=0, payload={"seq": 0})
                db.add(event)
                await db.commit()
                return event.id

        legacy_id = client.portal.call(insert_legacy_event)
        path = f"/ws/projects/{project_id}?after_seq={legacy_id}"
        with client.websocket_connect(path) as websocket:
            event = websocket.receive_json()
            assert (event["type"], event["seq"], event["payload"]["seq"]) == ("legacy", legacy_id, legacy_id)
            websocket.send_bytes(b"ignore binary")
            websocket.send_text("not json")
            websocket.send_json({"type": "subscribe", "after_seq": 2**63})
            websocket.send_json({"type": "ping"})
            assert websocket.receive_json() == {"type": "pong"}
            assert len(event_bus._subscribers) == before + 1

            cancelled = client.post(f"/api/projects/{project_id}/cancel")
            assert cancelled.status_code == 200
            task_event = websocket.receive_json()
            project_event = websocket.receive_json()
            assert [task_event["type"], project_event["type"]] == ["task_cancelled", "project_cancelled"]
            assert legacy_id < task_event["seq"] < project_event["seq"]

        assert len(event_bus._subscribers) == before
        with client.websocket_connect(f"/ws/projects/{project_id}?after_seq={task_event['seq'] + 1}") as websocket:
            assert websocket.receive_json()["seq"] == project_event["seq"]
        assert len(event_bus._subscribers) == before


def test_documented_sqlite_url_is_relative_to_repository():
    url = database.resolve_database_url("sqlite+aiosqlite:///./backend/data/platform.db")
    assert url.database == str(database.BASE_DIR / "data" / "platform.db")
    memory = database.resolve_database_url("sqlite+aiosqlite:///:memory:")
    assert memory.database == ":memory:"


@pytest.mark.parametrize(("overrides", "expected_setting"), [
    ({"llm_api_key": "   "}, "LLM_API_KEY"),
    ({"llm_provider": "anthropic"}, "LLM_PROVIDER"),
    ({"llm_model": " "}, "LLM_MODEL"),
    ({"llm_base_url": "ftp://localhost/models"}, "LLM_BASE_URL"),
    ({"llm_base_url": "https://example.com/v1?secret=hidden"}, "LLM_BASE_URL"),
])
@pytest.mark.parametrize("previous_status", [ProjectStatus.PLANNING, ProjectStatus.FAILED])
async def test_model_config_error_keeps_project_and_tasks_unchanged(
    client, monkeypatch, overrides, expected_setting, previous_status,
):
    monkeypatch.setattr(registry_module, "_registry", None)
    settings = get_settings()
    config = {
        "llm_provider": "openai_compatible",
        "llm_api_key": "test-placeholder-never-use",
        "llm_model": "test-model",
        "llm_base_url": "https://example.com/v1",
    }
    for key, value in (config | overrides).items():
        monkeypatch.setattr(settings, key, value)

    path = await project_path(client)
    project_id = path.rsplit("/", 1)[1]
    if previous_status == ProjectStatus.FAILED:
        async with database.async_session_factory() as db:
            project = await db.get(Project, project_id)
            project.status = previous_status
            pm = await db.scalar(select(Task).where(Task.project_id == project_id))
            pm.status = TaskStatus.FAILED
            pm.error = "previous error"
            pm.retry_count = 1
            await db.commit()

    before = (await client.get(path)).json()
    events_before = (await client.get(path + "/events")).json()
    response = await client.post(path + "/run")
    assert response.status_code == 503
    assert expected_setting in response.json()["detail"]
    assert "test-placeholder-never-use" not in response.text
    assert "secret=hidden" not in response.text
    assert (await client.get(path)).json() == before
    assert (await client.get(path + "/events")).json() == events_before
    assert project_id not in app.state.project_runs
    async with database.async_session_factory() as db:
        assert await db.scalar(select(AgentRun)) is None


async def test_publish_snapshot_is_private_and_excludes_history(client, monkeypatch):
    import shutil
    from pathlib import Path
    from app.services import publish
    from app.agents.git import _run_git

    path = await project_path(client)
    project = (await client.get(path)).json()
    ws = Path(project["workspace_path"])
    (ws / "src").mkdir()
    (ws / "src/app.py").write_text("version = 2")
    (ws / "src/test.db").write_bytes(b"private")
    (ws / ".git").mkdir()
    (ws / ".git/config").write_text("old workspace history")
    (ws / ".env").write_text("fixture")
    (ws / ".agent/notes.txt").write_text("notes")
    payload = {"repo_name": "demo"}
    assert (await client.post(path + "/publish-github", json=payload)).status_code == 409
    async with database.async_session_factory() as db:
        stored = await db.get(Project, project["id"])
        stored.status = ProjectStatus.COMPLETED
        await db.commit()

    calls = []

    async def fake_gh(gh, args, cwd, timeout):
        assert database.engine.sync_engine.pool.checkedout() == 0
        calls.append(args)
        if args[0] == "auth":
            return 0, ""
        assert "--private" in args and "--push" in args
        assert cwd != ws
        code, files, _ = await _run_git(["ls-files"], cwd)
        assert code == 0 and files.splitlines() == ["src/app.py"]
        assert (await _run_git(["rev-list", "--count", "HEAD"], cwd))[1].strip() == "1"
        assert (await client.delete(path)).status_code == 409
        assert (await client.post(path + "/iterate", json={"feedback": "change"})).status_code == 409
        assert (await client.patch(path, json={"skill_ids": ["webapp-testing"]})).status_code == 409
        return 0, "https://github.com/example/demo\n"

    monkeypatch.setattr(shutil, "which", lambda _: "gh")
    monkeypatch.setattr(publish, "_gh", fake_gh)
    response = await client.post(path + "/publish-github", json=payload)
    assert len(calls) == 2 and response.status_code == 200
    assert (await client.get(path)).json()["config"]["github_url"] == "https://github.com/example/demo"
    assert (ws / ".git/config").read_text() == "old workspace history"
    assert (await client.delete(path)).status_code == 200


async def test_symlink_project_parent_blocks_preview_and_cleanup(client, tmp_path):
    from pathlib import Path

    path = await project_path(client)
    ws = Path((await client.get(path)).json()["workspace_path"])
    moved = tmp_path / "outside"
    ws.parent.rename(moved)
    ws.parent.symlink_to(moved, target_is_directory=True)
    assert (await client.get(path + "/preview/status")).status_code == 404
    assert (await client.delete(path)).status_code == 200
    assert (moved / ws.name).exists()


async def test_provider_total_only_usage_is_consistent_across_views(client, isolated_project_db):
    from app.llm.fake import FakeProvider

    class BilledPM(BaseAgent):
        role = AgentRole.PM

        async def run(self, ctx):
            llm = FakeProvider({"total_tokens": 123, "prompt_tokens": 0, "completion_tokens": 0})
            await llm.generate([], max_tokens=3)
            return AgentResult(status=TaskStatus.SUCCESS)

    isolated_project_db.register(BilledPM())
    path = await project_path(client)
    assert (await client.post(path + "/run")).status_code == 200
    await wait_for_status(client, path, "completed")
    stats = (await client.get(path + "/metrics")).json()
    assert stats["total_tokens"] == stats["runs"][0]["total_tokens"] == 123
    assert stats["total_prompt_tokens"] == stats["total_completion_tokens"] == 0
    assert (await client.get(path + "/runs")).json()["items"][0]["total_tokens"] == 123
    assert (await client.get(path + "/events")).json()[-1]["payload"]["run_tokens"] == 123


async def test_stale_edit_and_run_cannot_replace_or_start_new_plan(client, isolated_project_db):
    path = await project_path(client)
    before = (await client.get(path)).json()
    version = {"expected_updated_at": before["updated_at"]}
    changes = {"name": "新版", "requirement": "按项目筛选", "skill_ids": ["webapp-testing"]}
    updated = await client.patch(path, params=version, json=changes)
    assert updated.status_code == 200
    assert updated.json()["updated_at"] != before["updated_at"]
    stale = await client.patch(path, params=version, json={"name": "旧窗口", "requirement": "旧需求", "skill_ids": []})
    assert stale.status_code == 409
    assert (await client.post(path + "/run", params=version)).status_code == 409
    assert (await client.delete(path, params=version)).status_code == 409
    current = (await client.get(path)).json()
    assert current["name"] == changes["name"] and current["requirement"] == changes["requirement"]
    assert current["config"]["skill_ids"] == changes["skill_ids"]
    assert current["tasks"][0]["input_data"] == {"project_name": "新版", "requirement": "按项目筛选"}
    assert current["status"] == "planning"
    assert (await client.get(path + "/runs")).json()["total"] == 0
    assert (await client.patch(path, params={"expected_updated_at": "invalid"}, json={"name": "x"})).status_code == 422

    pm = PausedPM()
    isolated_project_db.register(pm)
    latest = {"expected_updated_at": current["updated_at"]}
    assert (await client.post(path + "/run", params=latest)).status_code == 200
    await asyncio.wait_for(pm.started.wait(), timeout=3)
    assert (await client.post(path + "/cancel")).status_code == 200


async def test_stale_iteration_and_publish_do_not_start_work(client, monkeypatch):
    from app.services import publish
    from datetime import datetime, timedelta, timezone

    path = await project_path(client)
    async with database.async_session_factory() as db:
        project = await db.get(Project, path.split("/")[-1])
        project.status = ProjectStatus.COMPLETED
        await db.commit()
    original = (await client.get(path)).json()
    # SQLite returns a timezone-naive UTC value. An equivalent offset must match.
    utc = datetime.fromisoformat(original["updated_at"]).replace(tzinfo=timezone.utc)
    stamp = utc.astimezone(timezone(timedelta(hours=8))).isoformat()
    version = {"expected_updated_at": stamp}
    saved = await client.patch(path, params=version, json={"name": "下一版"})
    assert saved.status_code == 200
    monkeypatch.setattr(publish, "publish_snapshot", lambda *_: pytest.fail("unexpected publish"))
    assert (await client.post(path + "/publish-github", params=version, json={"repo_name": "demo"})).status_code == 409
    assert (await client.post(path + "/iterate", params=version, json={"feedback": "旧窗口"})).status_code == 409
    current = (await client.get(path)).json()
    assert current["status"] == "completed" and current["requirement"] == original["requirement"]
    assert current["config"] == original["config"]
    assert current["tasks"] == original["tasks"]
    assert (await client.delete(path, params={"expected_updated_at": saved.json()["updated_at"]})).status_code == 200


@pytest.mark.parametrize("change", ["unchanged", "edited", "deleted", "added", "legacy", "docker"])
async def test_delivery_evidence_distinguishes_retry_from_retest(client, isolated_project_db, change, monkeypatch):
    from pathlib import Path
    registry = isolated_project_db
    roles = ["architect", "backend", "frontend", "test", "review", "git"]
    parents = [["pm"], ["architect"], ["architect"], ["backend", "frontend"], ["test"], ["review"]]
    plan = [{"role": role, "depends_on": deps} for role, deps in zip(roles, parents)]
    registry.register(ScriptedAgent(AgentRole.PM, {"output": {"tasks": plan}}))
    for role in (AgentRole.ARCHITECT, AgentRole.BACKEND, AgentRole.FRONTEND):
        registry.register(ScriptedAgent(role))
    tester = ScriptedAgent(AgentRole.TEST, {"output": {
        "passed": 2, "total": 3, "failed": 0, "skipped": 1, "report_valid": True, "exit_code": 0, "sandbox": "local",
    }})
    reviewer = ScriptedAgent(AgentRole.REVIEW, {"output": {"verdict": "APPROVE"}})
    registry.register(tester)
    registry.register(reviewer)
    registry.register(ScriptedAgent(AgentRole.GIT, {"behavior": "fail"}))
    path = await project_path(client)

    async def run(action, status):
        assert (await client.post(path + "/" + action, json={"feedback": "新增测试"})).status_code == 200
        project = await wait_for_status(client, path, status)
        running = app.state.project_runs.get(project["id"])
        if running:
            await asyncio.wait_for(asyncio.shield(running[1]), timeout=3)
        return (await client.get(path + "/events")).json()[-1]["payload"]["delivery"]

    project = (await client.get(path)).json()
    src = Path(project["workspace_path"]) / "src"
    src.mkdir()
    target = src / "main.py"
    target.write_text("before")
    if change == "docker":
        tests = src / "backend/tests"
        tests.mkdir(parents=True)
        (tests / "test_demo.py").write_text("def test_add(): assert 1 + 1 == 2")
    first = await run("run", "failed")
    assert first["tests"]["status"] == "success" and not first["tests"]["reused"]
    registry.register(ScriptedAgent(AgentRole.GIT, {"output": {"head": "a" * 40}}))
    if change == "docker":
        from app.agents import test_agent as runner
        registry.register(runner.TestAgent(sandbox_backend="docker"))
        image = "sha256:" + "a" * 64
        async def command(args, cwd, **kwargs):
            if args[1] == "image":
                return 0, image
            assert args[1] == "run" and image in args
            import csv
            mount = next(v for v in args if v.endswith(",target=/out"))
            out = next(csv.reader([mount]))[1].removeprefix("source=")
            (Path(out) / "report.xml").write_text("<testsuite><testcase/></testsuite>")
            return 0, ""
        monkeypatch.setattr(runner, "which", lambda name: "/bin/docker")
        monkeypatch.setattr(runner, "_run_command", command)
        retry = await run("run", "completed")
        assert not retry["tests"]["reused"] and retry["tests"]["sandbox"] == "docker"
        assert retry["tests"]["image_id"] == image
        assert retry["retest_reason"] == "environment_changed" and reviewer.run_count == 2
        assert registry.get(AgentRole.BACKEND).run_count == 1
        report = (await client.get(path + "/report")).text
        assert "测试环境已变化" in report and image in report
        return
    if change == "edited":
        target.write_text("edited")
    elif change == "deleted":
        target.unlink()
    elif change == "added":
        (src / "test_new.py").write_text("new")
    elif change == "legacy":
        async with database.async_session_factory() as db:
            test = await db.scalar(select(Task).where(Task.agent_role == AgentRole.TEST))
            test.output_data = {key: value for key, value in test.output_data.items() if key != "source_revision"}
            await db.commit()
    else:
        (src / "app.db").write_bytes(b"runtime")
        (src.parent / "notes.md").write_text("documentation")
    retry = await run("run", "completed")
    if change != "unchanged":
        assert tester.run_count == reviewer.run_count == 2
        assert not retry["tests"]["reused"] and not retry["review_reused"]
        assert retry["retest_reason"] == ("missing_revision" if change == "legacy" else "source_changed")
        assert target.exists() == (change != "deleted")
        assert registry.get(AgentRole.BACKEND).run_count == 1
        return
    assert retry["tests"]["reused"] and retry["review_reused"]
    assert tester.run_count == reviewer.run_count == 1
    registry.register(ScriptedAgent(AgentRole.TEST, {"behavior": "fail"}))
    iteration = await run("iterate", "failed")
    assert iteration["tests"] == {"status": "failed", "reused": False}
    report = (await client.get(path + "/report")).raise_for_status().text
    assert "沿用上次结果 · 通过 2/3，失败 0，跳过 1" in report
    assert "沿用上次结果 · 通过 | " + "a" * 40 in report
    assert "失败 | 暂无有效统计" in report
    assert report.count("a" * 40) == 1


@pytest.mark.parametrize("failure,attempts", [
    ("project_started", 0), ("agent_started", 0), ("agent_completed", 1), ("task_completed", 1),
])
async def test_unrecorded_attempt_never_completes_or_repeats(
    client, isolated_project_db, fault_terminal_event, failure, attempts,
):
    pm = ScriptedAgent(AgentRole.PM)
    isolated_project_db.register(pm)
    path = await project_path(client)
    async with database.async_session_factory() as db:
        task = await db.scalar(select(Task))
        task.max_retries = 2
        await db.commit()
    fault_terminal_event.add(failure)
    assert (await client.post(path + "/run")).status_code == 200
    project = await wait_for_status(client, path, "failed")
    assert pm.run_count == attempts
    assert project["tasks"][0]["status"] != "success"
    history = [event["type"] for event in (await client.get(path + "/events")).json()]
    assert history[-1] == "project_failed" and failure not in history
    attempts_saved = (await client.get(path + "/runs")).json()["items"]
    if failure in {"project_started", "agent_started"}:
        assert not attempts_saved and "task_started" not in history
    elif failure == "agent_completed":
        assert attempts_saved[0]["status"] == "failed"
    else:
        assert attempts_saved[0]["status"] == "success"


async def test_cached_agent_history_failure_does_not_duplicate_work(client, isolated_project_db, monkeypatch):
    from app.services.memory import MemoryService

    def out_of_space(*args):
        raise OSError("out of space")

    monkeypatch.setattr(MemoryService, "append_agent_memory", out_of_space)
    pm = ScriptedAgent(AgentRole.PM)
    isolated_project_db.register(pm)
    path = await project_path(client)
    assert (await client.post(path + "/run")).status_code == 200
    project = await wait_for_status(client, path, "completed")
    assert pm.run_count == 1 and project["tasks"][0]["status"] == "success"
    assert (await client.get(path + "/metrics")).json()["total_tokens"] == 80


async def test_delete_project_cleans_auxiliary_rows_and_preserves_neighbours(client):
    from app.models import GitCommit, TestResult

    paths = [await project_path(client) for _ in range(2)]
    ids = [path.rsplit("/", 1)[1] for path in paths]
    async with database.async_session_factory() as db:
        for pid in ids:
            db.add(TestResult(project_id=pid, suite="suite"))
            db.add(GitCommit(project_id=pid, hash="a" * 40, branch="main", message="delivery"))
        await db.commit()
    assert (await client.delete(paths[0])).status_code == 200
    async with database.async_session_factory() as db:
        for model in (GitCommit, TestResult, StoredEvent, Task):
            assert list(await db.scalars(select(model.project_id))) == [ids[1]]


async def test_project_and_task_timestamps_are_utc_and_tasks_match_detail(client, isolated_project_db):
    from datetime import datetime, timedelta

    isolated_project_db.register(ScriptedAgent(AgentRole.PM))
    path = await project_path(client)
    assert (await client.post(path + "/run")).status_code == 200
    detail = await wait_for_status(client, path, "completed")
    tasks = (await client.get(path + "/tasks")).json()
    assert detail["tasks"] == tasks
    for row in [detail, tasks[0], (await client.get("/api/projects")).json()[0]]:
        for field, value in row.items():
            if field.endswith("_at"):
                assert datetime.fromisoformat(value).utcoffset() == timedelta(0)


@pytest.mark.parametrize("action", ["run", "iterate"])
async def test_change_during_preview_stop_never_claims_stale_input(client, monkeypatch, isolated_project_db, action):
    from app.services.preview_runner import preview_runner

    path = await project_path(client)
    if action == "iterate":
        assert (await client.post(path + "/cancel")).status_code == 200
    before = (await client.get(path)).json()

    async def change_while_waiting(pid):
        async with database.async_session_factory() as db:
            (await db.get(Project, pid)).name = "newer"
            await db.commit()

    monkeypatch.setattr(preview_runner, "stop", change_while_waiting)
    response = await client.post(path + "/" + action, json={"feedback": "feedback"})
    assert response.status_code == 409
    after = (await client.get(path)).json()
    assert after["name"] == "newer" and after["status"] == before["status"]
    assert after["config"] == before["config"] and after["requirement"] == before["requirement"]
    assert after["id"] not in app.state.project_runs


@pytest.mark.parametrize("action", ["start", "stop"])
async def test_preview_releases_database_connection_before_process_work(client, monkeypatch, action):
    from app.services.preview_runner import preview_runner

    monkeypatch.setattr(config, "IN_COMPOSE", False)
    path = await project_path(client)
    checked_out = []

    async def observe_preview(project_id, *args, **kwargs):
        checked_out.append(database.engine.pool.checkedout())
        return {"running": action == "start"}

    monkeypatch.setattr(preview_runner, action, observe_preview)
    assert (await client.post(f"/api/projects/missing/preview/{action}")).status_code == 404
    response = await client.post(f"{path}/preview/{action}")
    assert response.status_code == 200
    assert checked_out == [0]

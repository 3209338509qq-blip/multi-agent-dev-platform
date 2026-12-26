"""Offline checks for the single browser launch of a fresh transfer project."""
import asyncio
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest


@pytest.fixture
def live(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import live_compose
    return live_compose


async def test_transfer_refuses_existing_compose_projects_before_model_setup(live, monkeypatch, tmp_path):
    def respond(request):
        assert request.method == "GET" and request.url.path == "/api/projects"
        return httpx.Response(200, json=[{"id": "old"}])

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(live, "httpx", SimpleNamespace(
        Client=partial(httpx.Client, transport=transport),
        AsyncClient=partial(httpx.AsyncClient, transport=transport),
    ))
    monkeypatch.setattr(live, "wait_ready", lambda _: None)
    monkeypatch.setattr(live, "relay", lambda *args: pytest.fail("started the model relay"))
    stack = (lambda *args: "127.0.0.1:8000", [], {})
    with pytest.raises(RuntimeError, match="empty Compose database"):
        await live.develop(tmp_path, stack, None, live.TRANSFER)


async def test_transfer_rejects_api_fallback_and_continuation_before_creation(live):
    client, browser = AsyncMock(), AsyncMock()
    client.post.side_effect = AssertionError("attempted an API write")
    for invalid in (None, False):
        with pytest.raises(ValueError, match="browser"):
            await live.run_project(client, live.TRANSFER, browser=invalid)
    for options in ({"prepare_workspace": lambda _: pytest.fail("seeded")}, {"repair_seconds": 1}):
        with pytest.raises(ValueError, match="fresh"):
            await live.run_project(client, live.TRANSFER, browser=browser, **options)
    browser.assert_not_awaited()
    assert not client.mock_calls


@pytest.mark.parametrize("change", [
    {"name": "other"}, {"requirement": "edited"}, {"status": "coding"},
    {"config": {"skill_ids": ["unexpected"]}},
])
async def test_transfer_validates_browser_creation_before_launch(live, change):
    scenario = live.TRANSFER
    spec = {"name": scenario.name, "requirement": scenario.requirement}
    browser = AsyncMock(return_value={**spec, "id": "a" * 32, "status": "planning", **change})
    client = AsyncMock()
    with pytest.raises(RuntimeError, match="Browser"):
        await live.run_project(client, scenario, browser=browser)
    browser.assert_awaited_once_with("create", spec)
    assert not client.mock_calls


@pytest.mark.parametrize("problem", [None, "files", "runs", "hidden_runs", "browser_error", "failed",
                                     "restart", "late_restart"])
async def test_transfer_uses_browser_once_and_checks_history_between_actions(live, monkeypatch, problem):
    scenario = live.TRANSFER
    project_id = "b" * 32
    path = "/api/projects/" + project_id
    steps = []

    async def browser(action, payload):
        steps.append(action)
        if action == "create":
            assert payload == {"name": scenario.name, "requirement": scenario.requirement}
            return {**payload, "id": project_id, "status": "planning", "config": {"skill_ids": []}}
        assert action == "run" and payload == {"id": project_id, "name": scenario.name}
        if problem == "browser_error":
            raise RuntimeError("lost launch response")
        return {"status": "started"}

    def respond(request):
        assert request.method == "GET", "Only the browser may create or launch a transfer"
        endpoint = request.url.path.removeprefix(path)
        steps.append(endpoint)
        if endpoint == "/artifacts":
            return httpx.Response(200, json={"files": ["old"] if problem == "files" else []})
        if endpoint == "/runs":
            return httpx.Response(200, json={"items": [{}] if problem == "runs" else [],
                                             "total": int(problem in ("runs", "hidden_runs"))})
        if endpoint == "/events":
            # A second start on the next page must not evade the single-run check.
            cursor = int(request.url.params["after_seq"])
            if cursor == 0:
                return httpx.Response(200, json=[{"seq": 2, "type": "project_started", "payload": {}}])
            assert cursor == 3
            events = [{"seq": 3, "type": "project_started", "payload": {}}] if problem == "restart" else []
            terminal = "project_failed" if problem == "failed" else "project_completed"
            events.append({"seq": 4, "type": terminal, "payload": {"run_tokens": 42}})
            if problem == "late_restart":
                events.append({"seq": 5, "type": "project_started", "payload": {}})
            return httpx.Response(200, json=events)
        assert endpoint == "" and problem == "failed"
        return httpx.Response(200, json={"tasks": [{"error": "generation stopped"}]})

    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(respond)) as client:
        run = live.run_project(client, scenario, browser=browser)
        if problem:
            message = {"failed": "generation stopped", "restart": "exactly one", "late_restart": "exactly one",
                       "browser_error": "lost launch response"}.get(problem, "empty")
            with pytest.raises(RuntimeError, match=message):
                await run
        else:
            _, actual, seq, payload = await run
            assert (actual, seq, payload["run_tokens"]) == (path, 4, 42)
            assert payload["fresh_run"] == {"initial_files": 0, "initial_runs": 0, "starts": 1}
    if problem in ("files", "runs", "hidden_runs"):
        assert "run" not in steps
        return
    expected = ["create", "/artifacts", "/runs", "run"]
    if problem != "browser_error":
        expected += ["/events", "/events"]
    if problem == "failed":
        expected.append("")
    assert steps == expected


@pytest.mark.parametrize("arguments, error", [
    (["--resume-backend", "old"], "--resume-backend"),
    (["--repair-seconds", "10"], "single run"),
    ([], "single run"),
])
async def test_transfer_cli_refuses_continuation_before_credentials(live, monkeypatch, capsys, arguments, error):
    monkeypatch.setattr(sys, "argv", ["live_compose", "--scenario", "transfer", *arguments])
    monkeypatch.setenv("MADP_SMOKE_REPAIR_SECONDS", "0" if arguments else "10")
    monkeypatch.setattr(live, "credentials", lambda: pytest.fail("requested model credentials"))
    with pytest.raises(SystemExit) as exc:
        await live.main()
    assert exc.value.code == 2 and error in capsys.readouterr().err


async def test_git_head_failure_preserves_diagnostics_after_model_relay_closes(live, monkeypatch, tmp_path):
    transport = httpx.MockTransport(lambda req: httpx.Response(
        200, json=[] if req.method == "GET" else {"compose_mode": True, "has_api_key": True}))
    monkeypatch.setattr(live, "httpx", SimpleNamespace(
        Client=partial(httpx.Client, transport=transport),
        AsyncClient=partial(httpx.AsyncClient, transport=transport),
    ))
    monkeypatch.setattr(live, "wait_ready", lambda _: None)

    @asynccontextmanager
    async def relay(*_):
        yield {}

    def compose(command, *args, **kwargs):
        if command == "port":
            return "127.0.0.1:8000"
        assert command == "exec" and args[-1] == "HEAD"
        raise RuntimeError("Could not get Git HEAD")

    save = AsyncMock()
    monkeypatch.setattr(live, "relay", relay)
    monkeypatch.setattr(live, "run_project", AsyncMock(return_value=({"workspace_path": "/tmp/project"}, "", 1, {})))
    monkeypatch.setattr(live, "save_diagnostics", save)
    with pytest.raises(RuntimeError, match="Git HEAD"):
        await live.develop(tmp_path, (compose, [], {}), None, live.TRANSFER)
    save.assert_awaited_once()
    assert save.await_args.args[1:] == (tmp_path, [])


@pytest.mark.parametrize("invalid", [
    {"fresh_run": {"initial_files": False, "initial_runs": 0, "starts": 1}},
    {"compose": False}, {"launch": "api"}, {"previous_failure": {}}, {"starting_archive_sha256": "old"},
    {"workbench_verified": False}, {"workbench_verified": 1}, {"budget_used": 1}, {"reported_tokens": False},
    {"estimated": -5}, {"iteration": False}, {"model_calls": [200] * 5 + [True]}, {"tests": ["pass"]},
    {"runs": [None]}, {"commit": ["a"]}, {"delivery": None},
    {"model_calls": [200] * 4 + [502]}, {"runs": []}, {"model_calls": [200] * 13},
    {"commit": "main"}, {"review_reused": True}, {"iteration": 1}, {"verdict": "REQUEST_CHANGES"},
    {"smoke_only": True}, {"reused": True}, {"status": "failed"}, {"exit_code": 1},
    {"passed": 9, "total": 9}, {"failed": False}, {"total": 12}, {"skipped": -1}, {"passed": 10.0},
])
def test_replay_requires_fresh_consistent_evidence(live, invalid):
    from verify_transfer import check_origin

    tests = dict(passed=10, failed=0, total=10, skipped=0, report_valid=True, status="success",
                 exit_code=0, smoke_only=False, reused=False)
    delivery = dict(commit="c" * 40, tests=tests, iteration=0, review_reused=False, verdict="APPROVE")
    evidence = dict(fresh_run=dict(initial_files=0, initial_runs=0, starts=1), compose=True, launch="chromium",
                    workbench_verified=True, budget_used=120, estimated=120, reported_tokens=0,
                    model_calls=[200] * 5, delivery=delivery, runs=[
                        dict(agent_role=role, status="success", model="example" if role not in ("test", "git") else None)
                        for role in ("pm", "architect", "backend", "frontend", "test", "review", "git")])
    check_origin(evidence)
    key = next(iter(invalid))
    target = tests if key in tests else delivery if key in delivery else evidence
    target.update(invalid)
    with pytest.raises((SystemExit, RuntimeError)):
        check_origin(evidence)

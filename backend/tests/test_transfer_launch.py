"""Offline checks for one-shot browser launches from a fresh project."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest


RELAY = {"llm_model": "example-model", "llm_base_url": "http://127.0.0.1:9876/v1",
         "llm_api_key": "temporary-test-key", "max_parallel_tasks": 1}
CONFIG = {"compose_mode": True, "has_api_key": True, "llm_provider": "openai_compatible",
          "llm_model": RELAY["llm_model"], "llm_base_url": RELAY["llm_base_url"],
          "max_parallel_tasks": 1, "project_token_budget": 100000, "debug_max_rounds": 2, "sandbox_backend": "local"}


@pytest.fixture
def live(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import live_compose
    return live_compose


@pytest.fixture(params=["transfer", "fulfillment", "rental"])
def scenario(request, live):
    return live.SCENARIOS[request.param]


async def test_browser_refuses_existing_compose_projects_before_model_setup(live, scenario, monkeypatch, tmp_path):
    def respond(request):
        assert request.method == "GET" and request.url.path == "/api/projects"
        return httpx.Response(200, json=[{"id": "old"}])

    mock_stack_http(live, monkeypatch, respond)
    monkeypatch.setattr(live, "relay", lambda *args: pytest.fail("started the model relay"))
    stack = (lambda *args: "127.0.0.1:8000", [], {})
    with pytest.raises(RuntimeError, match="empty Compose database"):
        await live.develop(tmp_path, stack, None, scenario)


async def test_browser_rejects_api_fallback_and_continuation_before_creation(live, scenario):
    client, browser = AsyncMock(), AsyncMock()
    client.post.side_effect = AssertionError("attempted an API write")
    for invalid in (None, False):
        with pytest.raises(ValueError, match="browser"):
            await live.run_project(client, scenario, browser=invalid)
    for options in ({"prepare_workspace": lambda _: pytest.fail("seeded")}, {"repair_seconds": 1}):
        with pytest.raises(ValueError, match="fresh"):
            await live.run_project(client, scenario, browser=browser, **options)
    browser.assert_not_awaited()
    assert not client.mock_calls


@pytest.mark.parametrize("change", [
    {"name": "other"}, {"requirement": "edited"}, {"status": "coding"},
    {"config": {"skill_ids": ["unexpected"]}},
])
async def test_browser_validates_project_creation_before_launch(live, scenario, change):
    spec = {"name": scenario.name, "requirement": scenario.requirement}
    browser = AsyncMock(return_value={**spec, "id": "a" * 32, "status": "planning", **change})
    client = AsyncMock()
    with pytest.raises(RuntimeError, match="Browser"):
        await live.run_project(client, scenario, browser=browser)
    browser.assert_awaited_once_with("create", spec)
    assert not client.mock_calls


@pytest.mark.parametrize("problem", [None, "files", "runs", "hidden_runs", "missing_total", "bool_total",
                                     "float_total", "browser_error", "failed", "restart", "late_restart"])
async def test_single_launch_checks_history_between_browser_actions(live, scenario, monkeypatch, problem):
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
        assert request.method == "GET", "Only the browser may create or launch a project"
        endpoint = request.url.path.removeprefix(path)
        steps.append(endpoint)
        if endpoint == "/artifacts":
            return httpx.Response(200, json={"files": ["old"] if problem == "files" else []})
        if endpoint == "/runs":
            counts = {"runs": 1, "hidden_runs": 1, "bool_total": False, "float_total": 0.0}
            data = {"items": [{}] if problem == "runs" else []}
            if problem != "missing_total":
                data["total"] = counts.get(problem, 0)
            return httpx.Response(200, json=data)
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
    if problem in ("files", "runs", "hidden_runs", "missing_total", "bool_total", "float_total"):
        assert steps == ["create", "/artifacts", "/runs"]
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
@pytest.mark.parametrize("name", ["transfer", "fulfillment"])
async def test_cli_refuses_continuation_before_credentials(live, name, monkeypatch, capsys, arguments, error):
    monkeypatch.setattr(sys, "argv", ["live_compose", "--scenario", name, *arguments])
    monkeypatch.setenv("MADP_SMOKE_REPAIR_SECONDS", "0" if arguments else "10")
    monkeypatch.setattr(live, "credentials", lambda: pytest.fail("requested model credentials"))
    with pytest.raises(SystemExit) as exc:
        await live.main()
    assert exc.value.code == 2 and error in capsys.readouterr().err


async def test_cli_keeps_credentials_in_relay_and_replays_after_teardown(live, monkeypatch, tmp_path):
    from app.agents.test_agent import TestAgent

    key = "offline-example"
    env = {"MADP_SMOKE_BASE_URL": "https://model.invalid/v1", "MADP_SMOKE_MODEL": "example",
           "MADP_SMOKE_API_KEY": key, "ANOTHER_KEY": f" {key} ", "OTHER": "keep"}
    stages = []
    run_dir = None

    async def preflight(self):
        assert "MADP_SMOKE_API_KEY" not in env and "ANOTHER_KEY" not in env
        assert env["OTHER"] == "keep"
        stages.append("preflight")

    def command(args, **kwargs):
        assert kwargs["check"] and key not in str((args, kwargs, env))
        if args[0] == "node":
            stages.append("browser")
        else:
            assert args == [sys.executable, "scripts/verify_fulfillment.py", str(run_dir)]
            stages.append("replay")

    @contextmanager
    def stack(settings):
        assert key not in settings
        yield (lambda *args: stages.append("up"), [], {})
        stages.append("down")

    async def develop(root, stack, upstream, scenario, repair_seconds, starting_sha):
        nonlocal run_dir
        assert upstream == ("https://model.invalid/v1/chat/completions", "example", key)
        assert root.parent == tmp_path / "dist/live" and root.name.startswith("compose-fulfillment-")
        assert root.is_dir() and not list(root.iterdir())
        assert scenario == live.FULFILLMENT and repair_seconds == 0 and starting_sha is None
        run_dir = root
        stages.append("develop")

    monkeypatch.setattr(sys, "argv", ["live_compose", "--scenario", "fulfillment"])
    monkeypatch.setattr(live, "os", SimpleNamespace(environ=env, getenv=env.get))
    monkeypatch.setattr(live, "ROOT", tmp_path)
    monkeypatch.setattr(TestAgent, "preflight", preflight)
    monkeypatch.setattr(live, "subprocess", SimpleNamespace(run=command))
    monkeypatch.setattr(live, "isolated_stack", stack)
    monkeypatch.setattr(live, "develop", develop)
    await live.main()
    assert stages == ["preflight", "browser", "up", "develop", "down", "replay"]


def mock_stack_http(live, monkeypatch, respond):
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(live, "httpx", SimpleNamespace(
        Client=partial(httpx.Client, transport=transport),
        AsyncClient=partial(httpx.AsyncClient, transport=transport),
    ))
    monkeypatch.setattr(live, "wait_ready", lambda _: None)

    @asynccontextmanager
    async def relay(*_):
        yield RELAY.copy()

    monkeypatch.setattr(live, "relay", relay)


@pytest.mark.parametrize("field,value", [
    ("compose_mode", False), ("compose_mode", "false"), ("has_api_key", False), ("has_api_key", 1),
    ("llm_model", "old-model"), ("llm_model", None), ("llm_base_url", "http://127.0.0.1:1111/v1"),
    ("llm_base_url", None),
])
async def test_fulfillment_checks_relay_config_before_browser_launch(live, monkeypatch, tmp_path, field, value):
    def respond(request):
        if request.url.path == "/api/projects":
            assert request.method == "GET"
            return httpx.Response(200, json=[])
        assert request.method == "PUT" and request.url.path == "/api/system/config"
        assert json.loads(request.content) == RELAY
        config = {**CONFIG, field: value}
        if value is None:
            del config[field]
        return httpx.Response(200, json=config)

    mock_stack_http(live, monkeypatch, respond)
    run = AsyncMock(side_effect=AssertionError("launched before validating the relay"))
    monkeypatch.setattr(live, "run_project", run)
    with pytest.raises(RuntimeError, match="Compose"):
        await live.develop(tmp_path, (lambda *_: "127.0.0.1:8000", [], {}), None, live.FULFILLMENT)
    run.assert_not_awaited()
    assert not (tmp_path / "evidence.json").exists()


async def test_git_head_failure_preserves_diagnostics_after_model_relay_closes(live, monkeypatch, tmp_path):
    mock_stack_http(live, monkeypatch, lambda req: httpx.Response(
        200, json=[] if req.method == "GET" else CONFIG))

    def compose(command, *args, **kwargs):
        if command == "port":
            return "127.0.0.1:8000"
        assert command == "exec" and args[-1] == "HEAD"
        raise RuntimeError("Could not get Git HEAD")

    save = AsyncMock()
    monkeypatch.setattr(live, "run_project", AsyncMock(return_value=({"workspace_path": "/tmp/project"}, "", 1, {})))
    monkeypatch.setattr(live, "save_diagnostics", save)
    with pytest.raises(RuntimeError, match="Git HEAD"):
        await live.develop(tmp_path, (compose, [], {}), None, live.TRANSFER)
    save.assert_awaited_once()
    assert save.await_args.args[1:] == (tmp_path, [])


def browser_evidence(passed):
    tests = dict(passed=passed, failed=0, total=passed, skipped=0, report_valid=True, status="success",
                 exit_code=0, smoke_only=False, reused=False, sandbox="local")
    delivery = dict(commit="c" * 40, tests=tests, iteration=0, review_reused=False, verdict="APPROVE")
    roles = ("pm", "architect", "backend", "frontend", "test", "review", "git")
    runs = [dict(agent_role=role, status="success", model=None if role in ("test", "git") else RELAY["llm_model"])
            for role in roles]
    return dict(fresh_run=dict(initial_files=0, initial_runs=0, starts=1), compose=True, launch="chromium",
                workbench_verified=True, budget_used=120, estimated=120, reported_tokens=0,
                model_calls=[200] * 5, delivery=delivery, runs=runs)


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

    evidence = browser_evidence(10)
    delivery = evidence["delivery"]
    tests = delivery["tests"]
    check_origin(evidence)
    key = next(iter(invalid))
    target = tests if key in tests else delivery if key in delivery else evidence
    target.update(invalid)
    with pytest.raises((SystemExit, RuntimeError)):
        check_origin(evidence)


@pytest.mark.parametrize("field,invalid", [
    ("template", "多仓调拨"), ("template", None),
    ("requirement_sha256", "0" * 64), ("requirement_sha256", None),
])
@pytest.mark.parametrize("key,label,minimum", [("fulfillment", "订单履约", 12), ("rental", "设备租赁", 14)])
def test_replay_is_bound_to_the_production_template(live, field, invalid, key, label, minimum):
    from delivery_stack import check_browser_origin

    scenario = live.SCENARIOS[key]
    template = json.loads((live.ROOT / f"frontend/src/templates/{key}.json").read_text(encoding="utf-8"))
    requirement = "\n".join(template["requirement"])
    assert scenario.name == template["name"]
    assert scenario.requirement == requirement
    assert scenario.template == template["label"] == label
    assert scenario.minimum_tests == minimum
    evidence = browser_evidence(minimum)
    evidence.update(template=template["label"], requirement_sha256=sha256(requirement.encode()).hexdigest())
    check_browser_origin(evidence, scenario)
    if invalid is None:
        del evidence[field]
    else:
        evidence[field] = invalid
    with pytest.raises(SystemExit, match="template"):
        check_browser_origin(evidence, scenario)


@pytest.mark.parametrize("key,minimum", [("fulfillment", 12), ("rental", 14)])
@pytest.mark.parametrize("problem", ["missing", "skipped", "sandbox"])
def test_complete_compose_tests_required(live, key, minimum, problem):
    from delivery_stack import check_browser_origin
    from live_delivery import check_single_delivery

    change = {
        "missing": {"passed": minimum - 1, "total": minimum - 1},
        "skipped": {"skipped": 1, "total": minimum + 1},
        "sandbox": {"sandbox": "docker"},
    }[problem]
    scenario = live.SCENARIOS[key]
    evidence = browser_evidence(minimum)
    evidence.update(template=scenario.template, requirement_sha256=sha256(scenario.requirement.encode()).hexdigest())
    evidence["delivery"]["tests"].update(change)
    if "sandbox" not in change:
        with pytest.raises(RuntimeError, match="business tests"):
            check_single_delivery(evidence["delivery"], scenario)
    with pytest.raises((RuntimeError, SystemExit), match="business tests|Compose backend"):
        check_browser_origin(evidence, scenario)

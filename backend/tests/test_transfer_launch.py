"""Offline checks for one-shot browser launches from a fresh project."""
import asyncio
from base64 import b64encode
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import httpx
import pytest


RELAY = {"llm_model": "example-model", "llm_base_url": "http://127.0.0.1:9876/v1",
         "llm_api_key": "temporary-test-key", "max_parallel_tasks": 1}
CONFIG = {"compose_mode": True, "has_api_key": True, "llm_provider": "openai_compatible",
          "llm_model": RELAY["llm_model"], "llm_base_url": RELAY["llm_base_url"],
          "max_parallel_tasks": 1, "project_token_budget": 100000, "debug_max_rounds": 2, "sandbox_backend": "local"}
TEMPLATES = [
    ("fulfillment", "订单履约", 12),
    ("rental", "设备租赁", 14),
    ("ticket", "演出票务", 16),
    ("rail", "城际联程", 18),
    ("dispatch", "冷链联运", 22),
]
BROWSER_SCENARIOS = ["transfer", *(key for key, _, _ in TEMPLATES)]


@pytest.fixture
def live(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import live_compose
    return live_compose


@pytest.fixture(params=BROWSER_SCENARIOS)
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
@pytest.mark.parametrize("name", BROWSER_SCENARIOS)
async def test_cli_refuses_continuation_before_credentials(live, name, monkeypatch, capsys, arguments, error):
    monkeypatch.setattr(sys, "argv", ["live_compose", "--scenario", name, *arguments])
    monkeypatch.setenv("MADP_SMOKE_REPAIR_SECONDS", "0" if arguments else "10")
    monkeypatch.setattr(live, "credentials", lambda: pytest.fail("requested model credentials"))
    with pytest.raises(SystemExit) as exc:
        await live.main()
    assert exc.value.code == 2 and error in capsys.readouterr().err


@pytest.mark.parametrize("name", BROWSER_SCENARIOS)
async def test_cli_keeps_credentials_in_relay_and_replays_after_teardown(live, name, monkeypatch, tmp_path):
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
            assert args == [sys.executable, f"scripts/verify_{name}.py", str(run_dir)]
            stages.append("replay")

    @contextmanager
    def stack(settings):
        assert key not in settings
        yield (lambda *args: stages.append("up"), [], {})
        stages.append("down")

    async def develop(root, stack, upstream, scenario, repair_seconds, starting_sha):
        nonlocal run_dir
        assert upstream == ("https://model.invalid/v1/chat/completions", "example", key)
        assert root.parent == tmp_path / "dist/live" and root.name.startswith(f"compose-{name}-")
        assert root.is_dir() and not list(root.iterdir())
        assert scenario == live.SCENARIOS[name] and repair_seconds == 0 and starting_sha is None
        run_dir = root
        stages.append("develop")

    monkeypatch.setattr(sys, "argv", ["live_compose", "--scenario", name])
    monkeypatch.setattr(live, "os", SimpleNamespace(environ=env, getenv=env.get))
    monkeypatch.setattr(live, "ROOT", tmp_path)
    monkeypatch.setattr(TestAgent, "preflight", preflight)
    monkeypatch.setattr(live, "subprocess", SimpleNamespace(run=command))
    monkeypatch.setattr(live, "isolated_stack", stack)
    monkeypatch.setattr(live, "develop", develop)
    await live.main()
    assert stages == ["preflight", "browser", "up", "develop", "down", "replay"]


def mock_stack_http(live, monkeypatch, respond, *, model_calls=()):
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(live, "httpx", SimpleNamespace(
        Client=partial(httpx.Client, transport=transport),
        AsyncClient=partial(httpx.AsyncClient, transport=transport),
    ))
    monkeypatch.setattr(live, "wait_ready", lambda _: None)

    @asynccontextmanager
    async def relay(command, env, upstream, calls):
        calls.extend(model_calls)
        yield RELAY.copy()

    monkeypatch.setattr(live, "relay", relay)


@pytest.mark.parametrize("field,value", [
    ("compose_mode", False), ("compose_mode", "false"), ("has_api_key", False), ("has_api_key", 1),
    ("llm_model", "old-model"), ("llm_model", None), ("llm_base_url", "http://127.0.0.1:1111/v1"),
    ("llm_base_url", None),
])
async def test_checks_relay_config_before_browser_launch(live, scenario, monkeypatch, tmp_path, field, value):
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
        await live.develop(tmp_path, (lambda *_: "127.0.0.1:8000", [], {}), None, scenario)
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
                workbench_verified=True, repeat_download_verified=True, budget_used=120, estimated=120, reported_tokens=0,
                model_calls=[200] * 5, delivery=delivery, runs=runs)


def scenario_evidence(scenario):
    evidence = browser_evidence(scenario.minimum_tests)
    if scenario.split_tests:
        evidence["project_token_budget"] = scenario.token_budget
        evidence["backend_stages"] = ["implementation", "tests"]
        evidence["model_calls"].append(200)
    if scenario.template:
        evidence.update(template=scenario.template, requirement_sha256=sha256(scenario.requirement.encode()).hexdigest())
    return evidence


@pytest.mark.parametrize("scenario", ["dispatch", "rail", "ticket", "rental", "fulfillment"])
def test_portable_verification_requires_exact_rebuild_without_mutating_delivery(live, tmp_path, monkeypatch, scenario):
    import delivery_example as packages

    source = BytesIO()
    with ZipFile(source, "w") as archive:
        for name in sorted(packages.SOURCES):
            archive.writestr(name, "delivered " + name)
    data = source.getvalue()
    (tmp_path / "delivery.zip").write_bytes(data)
    package = tmp_path / f"{scenario}-compose.zip"
    digest = packages.write_bundle(tmp_path, data, scenario)
    evidence = scenario_evidence(live.SCENARIOS[scenario])
    evidence.update(scenario=scenario, delivery_sha256=sha256(data).hexdigest(), portable_sha256=digest)
    receipt = tmp_path / "evidence.json"
    calls = []

    @contextmanager
    def gateway(command, folder, env, index, health, *, build):
        assert build and env[scenario.upper() + "_PORT"] == "0"
        assert folder.parent.parent == tmp_path and index == b"delivered src/frontend/index.html"
        assert (folder / "src/backend/app.py").read_bytes() == b"delivered src/backend/app.py"
        assert command[-2:] == ["-f", "compose.yaml"]
        yield None, None, lambda *args: calls.append(args)

    def check(client, recreate, proof):
        assert packages.PACKAGE_TESTS in calls[-1] and proof.name == "webkit"
        assert calls[-1][calls[-1].index("-c") + 2] == str(evidence["delivery"]["tests"]["passed"])
        return ["passed"], {"waves": 1}

    monkeypatch.setattr(packages, "gateway", gateway)
    monkeypatch.setitem(packages.EXAMPLES, scenario, ("/health", check))
    receipt.write_text(json.dumps(evidence))
    with pytest.raises(SystemExit, match="before testing"):
        packages.verify_delivery_package(tmp_path, scenario, "webkit")
    evidence["browser_verified"] = True
    receipt.write_text(json.dumps(evidence))
    original = package.read_bytes()
    package.write_bytes(original + b"changed")
    with pytest.raises(ValueError, match="changed"):
        packages.verify_delivery_package(tmp_path, scenario, "webkit")
    # A replacement package and a matching replacement digest are still
    # rejected before Docker sees any configuration from that archive.
    receipt.write_text(json.dumps(dict(evidence, portable_sha256=sha256(package.read_bytes()).hexdigest())))
    with pytest.raises(SystemExit, match="current runtime"):
        packages.verify_delivery_package(tmp_path, scenario, "webkit")
    assert not calls and not list(tmp_path.rglob("verified.json"))
    receipt.write_text(json.dumps(evidence))
    package.write_bytes(original)
    proof = packages.verify_delivery_package(tmp_path, scenario, "webkit")
    assert len(calls) == 1 and json.loads(receipt.read_bytes()) == evidence and package.read_bytes() == original
    result = json.loads((proof / "verified.json").read_bytes())
    assert result == {"delivery_sha256": evidence["delivery_sha256"], "portable_sha256": digest,
                      "browser": "webkit", "checks": ["passed"], "concurrency": {"waves": 1},
                      "tests_passed": evidence["delivery"]["tests"]["passed"]}


def backend_events(*stages, run_id="backend-run"):
    events = [("agent_started", None), *(("agent_stage", stage) for stage in stages), ("agent_completed", None)]
    return [dict(type=kind, task_id="impl", run_id=run_id, payload=dict(role="backend", stage=stage))
            for kind, stage in events]


def test_successful_backend_attempt_owns_both_stages(live):
    from live_delivery import completed_backend_stages

    failed = backend_events("implementation", "tests", run_id="prior-run")
    failed[-1]["type"] = "agent_failed"
    valid = backend_events("implementation", "tests")
    assert completed_backend_stages(failed + valid, "impl", "backend-run") == ["implementation", "tests"]
    for events in (failed, valid[1:], valid[:-1], backend_events("tests", "implementation"),
                   failed + backend_events("tests"), backend_events("implementation", "tests", "tests"),
                   [valid[0], dict(valid[1], task_id="other"), *valid[2:]],
                   [*valid[:2], dict(valid[2], run_id="prior-run"), valid[-1]],
                   [*valid[:-1], dict(valid[-1], run_id=None)],
                   valid + valid, backend_events("implementation", "tests", run_id="prior-run")):
        with pytest.raises(RuntimeError, match="successful backend attempt"):
            completed_backend_stages(events, "impl", "backend-run")
    with pytest.raises(RuntimeError, match="successful backend attempt"):
        completed_backend_stages(backend_events("implementation", "tests", run_id=None), "impl", None)


def test_rail_replay_requires_two_stages_and_an_extra_successful_request(live):
    from delivery_stack import check_browser_origin

    evidence = scenario_evidence(live.RAIL)
    check_browser_origin(evidence, live.RAIL)
    with pytest.raises(SystemExit, match="two-stage"):
        check_browser_origin(dict(evidence, model_calls=[200] * 5 + [502]), live.RAIL)
    for stages in (None, ["tests", "implementation"], ["implementation"], True):
        with pytest.raises(SystemExit, match="two-stage"):
            check_browser_origin(dict(evidence, backend_stages=stages), live.RAIL)


@pytest.mark.parametrize("value", [False, 1, "true", None])
async def test_rail_requires_split_generation_before_spending(live, tmp_path, monkeypatch, value):
    def respond(request):
        if request.url.path == "/api/projects":
            return httpx.Response(200, json=[])
        assert request.url.path == "/api/system/config"
        config = dict(CONFIG)
        if value is not None:
            config["backend_split_tests"] = value
        return httpx.Response(200, json=config)

    mock_stack_http(live, monkeypatch, respond)
    run = AsyncMock()
    monkeypatch.setattr(live, "run_project", run)
    with pytest.raises(RuntimeError, match="two-stage"):
        await live.develop(tmp_path, (lambda *_: "127.0.0.1:8000", [], {}), None, live.RAIL)
    run.assert_not_awaited()


async def test_rail_launch_receipt_replays_the_same_snapshot_after_export_is_edited(live, monkeypatch, tmp_path):
    """Exercise the real receipt writer and reader with offline transports, without executing any ZIP contents."""
    from delivery_bundle import SOURCES, write_bundle
    from delivery_stack import check_browser_origin, read_delivery

    expected = scenario_evidence(live.RAIL)
    head = expected["delivery"]["commit"]
    project_id = "d" * 32
    path = "/api/projects/" + project_id
    actions = []
    snapshot = BytesIO()
    with ZipFile(snapshot, "w") as archive:
        for name in sorted(SOURCES | {"docs/review_report.md"}):
            archive.writestr(name, "original " + name)
    data = snapshot.getvalue()
    digest = sha256(data)
    payload = dict(delivery=expected["delivery"], run_tokens=120, estimated_tokens=80)

    def respond(request):
        endpoint = request.url.path.removeprefix(path)
        if endpoint == "/api/system/config":
            assert request.method == "PUT" and json.loads(request.content) == RELAY
            return httpx.Response(200, json=dict(CONFIG, backend_split_tests=True))
        assert request.method == "GET"
        if endpoint == "/deliveries/6/download":
            actions.append("download")
            return httpx.Response(200, content=data, headers={
                "x-delivery-commit": head, "content-digest": f"sha-256=:{b64encode(digest.digest()).decode()}:",
            })
        if endpoint == "/report":
            return httpx.Response(200, text=f"{head} APPROVE **执行环境**：本地隔离虚拟环境\n| 项目启动次数 | 1 |")
        runs = [dict(row, id=row["agent_role"] + "-run", task_id="impl" if row["agent_role"] == "backend" else row["agent_role"],
                     duration_ms=10) for row in expected["runs"]] if "run" in actions else []
        return httpx.Response(200, json={
            "/api/projects": [], "/artifacts": {"files": []}, "/runs": {"items": runs, "total": len(runs)},
            "/events": [{"seq": 1, "type": "project_started", "payload": {}},
                        *[dict(e, seq=i) for i, e in enumerate(backend_events("implementation", "tests"), start=2)],
                        {"seq": 6, "type": "project_completed", "payload": payload}],
            "/metrics": {"estimated_tokens": 80, "total_tokens": 40},
        }[endpoint])

    def browser(args, **kwargs):
        if args[1] == "frontend/scripts/check-compose.mjs":
            assert args[-2:] == ["rail", str(tmp_path)]
            actions.append("workbench")
            return
        assert args[1] == "frontend/scripts/start-delivery.mjs" and args[-1] == "城际联程"
        actions.append(args[-2])
        spec = json.loads(kwargs["input"])
        if args[-2] == "create":
            assert spec == {"name": "经纬 · 城际联程", "requirement": live.RAIL.requirement}
            spec.update(id=project_id, status="planning", workspace_path="/workspace/projects/" + project_id)
        return SimpleNamespace(stdout=json.dumps(spec))

    mock_stack_http(live, monkeypatch, respond, model_calls=expected["model_calls"])
    monkeypatch.setattr(live, "subprocess", SimpleNamespace(run=browser, PIPE=live.subprocess.PIPE))
    stack = (lambda command, *args, **kwargs: "127.0.0.1:8000" if command == "port" else head, [], {})
    await live.develop(tmp_path, stack, None, live.RAIL)
    assert actions == ["create", "run", "download", "download", "workbench"]
    app = "src/backend/app.py"
    (tmp_path / "exported" / app).write_bytes(b"later edit")
    receipt, verified = read_delivery(tmp_path, "rail")
    check_browser_origin(receipt, live.RAIL)
    assert receipt["backend_stages"] == expected["backend_stages"]
    assert receipt["delivery_sha256"] == digest.hexdigest() and verified == data
    assert receipt["requirement_sha256"] == expected["requirement_sha256"]
    assert (receipt["reported_tokens"], receipt["estimated"], receipt["budget_used"]) == (40, 80, 120)
    write_bundle(tmp_path, verified, "rail")
    with ZipFile(tmp_path / "rail-compose.zip") as package:
        assert package.read("rail-compose/" + app) == ("original " + app).encode()
    (tmp_path / "delivery.zip").write_bytes(data + b"changed")
    with pytest.raises(SystemExit, match="checksum"):
        read_delivery(tmp_path, "rail")


def test_repeat_download_evidence_is_required_for_new_runs_but_legacy_receipts_still_replay(live, scenario):
    from delivery_stack import check_browser_origin

    evidence = scenario_evidence(scenario)
    check_browser_origin(evidence, scenario)
    for invalid in (False, 1, "true", None):
        with pytest.raises(SystemExit, match="repeat download"):
            check_browser_origin(dict(evidence, repeat_download_verified=invalid), scenario)

    del evidence["repeat_download_verified"]
    if scenario is live.TICKET or scenario.split_tests:
        with pytest.raises(SystemExit, match="repeat download"):
            check_browser_origin(evidence, scenario)
    else:
        check_browser_origin(evidence, scenario)


@pytest.mark.parametrize("name,other", [("ticket", "rental"), ("rail", "ticket"), ("dispatch", "rail")])
def test_delivery_requires_its_own_template_and_every_stage_after_internal_retry(live, tmp_path, name, other):
    from delivery_stack import check_browser_origin, read_delivery

    scenario = live.SCENARIOS[name]
    evidence = scenario_evidence(scenario)
    evidence["runs"].insert(0, dict(agent_role="pm", status="failed", model=RELAY["llm_model"]))
    evidence["model_calls"].append(200)
    check_browser_origin(evidence, scenario)
    for stage in ("pm", "architect", "backend", "frontend", "test", "review", "git"):
        runs = [row for row in evidence["runs"] if row["agent_role"] != stage or row["status"] != "success"]
        with pytest.raises(SystemExit, match="stages"):
            check_browser_origin(dict(evidence, runs=runs), scenario)

    # Both demos expose /api/desk. A matching checksum and passing test count
    # cannot substitute for the correct scenario and requirement receipt.
    (tmp_path / "delivery.zip").write_bytes(b"checked")
    evidence.update(scenario=other, delivery_sha256=sha256(b"checked").hexdigest())
    (tmp_path / "evidence.json").write_text(json.dumps(evidence))
    with pytest.raises(SystemExit, match=name):
        read_delivery(tmp_path, name)
    with pytest.raises(SystemExit, match="template"):
        check_browser_origin(evidence, live.SCENARIOS[other])


@pytest.mark.parametrize("name", ["transfer", "rail", "dispatch"])
@pytest.mark.parametrize("invalid", [
    {"fresh_run": {"initial_files": False, "initial_runs": 0, "starts": 1}},
    {"fresh_run": {"initial_files": 0, "initial_runs": 0, "starts": True}},
    {"fresh_run": {"initial_files": 0, "initial_runs": 0, "starts": 2}},
    {"compose": False}, {"launch": "api"}, {"previous_failure": {}}, {"starting_archive_sha256": "old"},
    {"workbench_verified": False}, {"workbench_verified": 1}, {"budget_used": 1}, {"reported_tokens": False},
    {"estimated": -5}, {"iteration": False}, {"model_calls": [200] * 5 + [True]}, {"tests": ["pass"]},
    {"runs": [None]}, {"commit": ["a"]}, {"delivery": None},
    {"model_calls": [200] * 4 + [502]}, {"runs": []}, {"model_calls": [200] * 13},
    {"commit": "main"}, {"review_reused": True}, {"iteration": 1}, {"verdict": "REQUEST_CHANGES"},
    {"smoke_only": True}, {"reused": True}, {"status": "failed"}, {"exit_code": 1},
    {"passed": 9, "total": 9}, {"failed": False}, {"total": 12}, {"skipped": -1}, {"passed": 10.0},
])
def test_replay_requires_fresh_consistent_evidence(live, name, invalid):
    from delivery_stack import check_browser_origin
    from verify_transfer import check_origin as check_transfer

    scenario = live.SCENARIOS[name]
    check_origin = check_transfer if name == "transfer" else partial(check_browser_origin, scenario=scenario)
    evidence = browser_evidence(10) if name == "transfer" else scenario_evidence(scenario)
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
@pytest.mark.parametrize("key,label,minimum", TEMPLATES)
def test_replay_is_bound_to_the_production_template(live, field, invalid, key, label, minimum):
    from delivery_stack import check_browser_origin

    scenario = live.SCENARIOS[key]
    template = json.loads((live.ROOT / f"frontend/src/templates/{key}.json").read_text(encoding="utf-8"))
    requirement = "\n".join(template["requirement"])
    assert scenario.name == template["name"]
    assert scenario.requirement == requirement
    assert scenario.template == template["label"] == label
    assert scenario.minimum_tests == minimum
    evidence = scenario_evidence(scenario)
    evidence.update(template=template["label"], requirement_sha256=sha256(requirement.encode()).hexdigest())
    check_browser_origin(evidence, scenario)
    if invalid is None:
        del evidence[field]
    else:
        evidence[field] = invalid
    with pytest.raises(SystemExit, match="template"):
        check_browser_origin(evidence, scenario)


@pytest.mark.parametrize("key,minimum", [(key, n) for key, _, n in TEMPLATES])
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
    evidence = scenario_evidence(scenario)
    evidence["delivery"]["tests"].update(change)
    if "sandbox" not in change:
        with pytest.raises(RuntimeError, match="business tests"):
            check_single_delivery(evidence["delivery"], scenario)
    with pytest.raises((RuntimeError, SystemExit), match="business tests|Compose backend"):
        check_browser_origin(evidence, scenario)


@pytest.mark.parametrize("invalid", [None, 100000, True, "160000", 160000.0])
def test_dispatch_limits_must_match_observed_events_and_receipt(live, invalid):
    from delivery_stack import check_browser_origin
    from live_delivery import observed_budget

    scenario = live.DISPATCH
    payload = dict(token_budget=scenario.token_budget)
    events = [dict(type=kind, payload=payload) for kind in ("project_started", "project_completed")]
    assert observed_budget(events, payload, scenario) == 160000
    assert "PROJECT_TOKEN_BUDGET=160000\n" in live.live_settings(120, split_tests=True, token_budget=scenario.token_budget)
    with pytest.raises(RuntimeError, match="budget"):
        observed_budget([dict(events[0], payload=dict(token_budget=invalid)), events[1]], payload, scenario)
    with pytest.raises(RuntimeError, match="budget"):
        observed_budget(events, dict(token_budget=invalid), scenario)
    evidence = scenario_evidence(scenario)
    with pytest.raises(SystemExit, match="budget"):
        check_browser_origin(dict(evidence, project_token_budget=invalid), scenario)

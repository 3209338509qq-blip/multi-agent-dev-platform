"""Exercise live acceptance boundaries without Docker, billing or any real credentials."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import httpx
import pytest


@pytest.fixture
def live(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import live_compose
    return live_compose


REQUEST = {
    "model": "test-model", "max_tokens": 100,
    "messages": [{"role": "user", "content": "测试"}],
}


def test_disposable_stack_bounds_docker_commands_and_cleans_up_after_timeout(live, monkeypatch):
    calls = []

    def docker(command, **options):
        calls.append((command, options["timeout"]))
        if "port" in command:
            raise live.subprocess.TimeoutExpired(command, options["timeout"])
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(live.subprocess, "run", docker)
    with pytest.raises(live.subprocess.TimeoutExpired):
        with live.isolated_stack() as (compose, command, _):
            compose(*live.UP, "--build")
            compose(*live.UP, "--no-build")
            compose("port", "frontend", "80")
    assert [timeout for _, timeout in calls] == [600, 180, 120, 120]
    assert calls[-1][0] == [*command, "down", "--volumes", "--rmi", "local"]


@pytest.mark.parametrize("value", ["1", "29", "1801", "120.5", "nan", "300\nEXTRA=1"])
def test_smoke_timeout_rejects_invalid_values(live, monkeypatch, value):
    monkeypatch.setenv("MADP_SMOKE_TIMEOUT_SECONDS", value)
    with pytest.raises(SystemExit, match="TIMEOUT"):
        live.model_timeout()


def test_smoke_timeout(live, monkeypatch):
    monkeypatch.delenv("MADP_SMOKE_TIMEOUT_SECONDS", raising=False)
    assert live.model_timeout() == 185
    for value in (30, 390, 600, 1200, 1201, 1800):
        monkeypatch.setenv("MADP_SMOKE_TIMEOUT_SECONDS", str(value))
        assert live.model_timeout() == value


@pytest.mark.parametrize(("seconds", "expected"), [(30, 1800), (600, 3600), (1200, 7200), (1800, 7200)])
def test_slow_provider_never_extends_the_project_deadline(live, seconds, expected):
    assert live.development_timeout(seconds, True) == expected
    assert live.development_timeout(seconds, False) == 1800


@pytest.mark.parametrize(("seconds", "agent_seconds", "split_seconds"), [
    (185, 1800, 1800), (600, 1800, 2490), (1200, 2460, 4890), (1800, 3660, 7200),
])
def test_live_settings_allow_one_full_retry_within_existing_limits(live, seconds, agent_seconds, split_seconds):
    from app.config import Settings

    env = dict(line.split("=", 1) for line in live.live_settings(seconds).splitlines())
    settings = Settings(_env_file=None, **{key.lower(): value for key, value in env.items()})
    assert settings.llm_timeout_seconds == seconds + 15
    assert settings.agent_timeout_seconds == agent_seconds
    assert settings.llm_max_retries == settings.task_max_retries == 1
    assert settings.project_token_budget == 100000
    assert not settings.backend_split_tests
    split = dict(line.split("=", 1) for line in live.live_settings(seconds, split_tests=True).splitlines())
    assert split == {**env, "BACKEND_SPLIT_TESTS": "1", "AGENT_TIMEOUT_SECONDS": str(split_seconds)}
    assert Settings(_env_file=None, **{k.lower(): v for k, v in split.items()}).backend_split_tests
    assert live.MAX_CALLS == 12


def test_requires_explicit_host_credentials(live, monkeypatch):
    monkeypatch.delenv("MADP_SMOKE_API_KEY", raising=False)
    monkeypatch.setenv("MADP_SMOKE_MODEL", "test-model")
    monkeypatch.setenv("MADP_SMOKE_BASE_URL", "http://127.0.0.1:9123/v1/")
    with pytest.raises(SystemExit, match="MADP_SMOKE_API_KEY"):
        live.credentials()
    monkeypatch.setenv("MADP_SMOKE_API_KEY", "test-key")
    assert live.credentials() == ("http://127.0.0.1:9123/v1/chat/completions", "test-model", "test-key")
    for url in ("http://remote.invalid/v1", "https://user:pass@host", "https://host/v1?key=test-key"):
        monkeypatch.setenv("MADP_SMOKE_BASE_URL", url)
        with pytest.raises(SystemExit, match="HTTPS"):
            live.credentials()


def test_relay_allows_only_bounded_text_requests(live):
    live.check_request(REQUEST, "test-model", 0)
    for change in ({"model": "other"}, {"max_tokens": True}, {"max_tokens": 24001},
                   {"tools": []}, {"headers": {}}, {"messages": [{"role": "user", "content": []}]}):
        with pytest.raises(RuntimeError):
            live.check_request({**REQUEST, **change}, "test-model", 0)
    with pytest.raises(RuntimeError):
        live.check_request(REQUEST, "test-model", live.MAX_CALLS)


def _mock_relay(live, monkeypatch, upstream, count):
    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: client)
    stream = asyncio.StreamReader()
    stream.feed_data((json.dumps(REQUEST) + "\n").encode() * count)
    stream.feed_eof()
    output = Mock(drain=AsyncMock())
    calls = []
    forward = live.forward(SimpleNamespace(stdout=stream, stdin=output),
                           "https://upstream.invalid/v1/chat/completions", "test-model", "test-key", calls)
    return forward, calls, output


async def test_relay_does_not_forward_credentials_or_follow_redirects(live, monkeypatch):
    responses = iter([
        httpx.Response(302, headers={"location": "https://wrong.invalid"}),
        httpx.Response(429, json={"error": {"code": "insufficient_quota", "message": "sensitive"}}),
        httpx.Response(401, text="sensitive"),
        httpx.Response(200, json={"choices": [{"text": "test-key"}]}),
        httpx.Response(200, json={"choices": [{"text": "OK"}]}),
    ])

    def upstream(request):
        assert str(request.url) == "https://upstream.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-key"
        assert json.loads(request.content) == REQUEST
        return next(responses)

    forward, calls, output = _mock_relay(live, monkeypatch, upstream, 5)
    with pytest.raises(RuntimeError, match="closed unexpectedly"):
        await forward
    assert calls == [302, 429, 401, 502, 200]
    wire = b"".join(call.args[0] for call in output.write.call_args_list)
    assert b"test-key" not in wire and b"sensitive" not in wire
    assert b"insufficient_quota" in wire and b"OK" in wire


async def test_relay_bounds_the_whole_response_and_recovers_after_transport_errors(live, monkeypatch, capsys):
    class StalledBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"choices":'
            await asyncio.Event().wait()

    ok = {"choices": [{"text": "OK"}]}
    responses = iter([
        httpx.Response(200, stream=StalledBody()),
        httpx.ReadTimeout("private diagnostic test-key"),
        httpx.ConnectError("private diagnostic test-key"),
        httpx.Response(200, json=ok),
    ])

    async def upstream(request):
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(live, "model_timeout", lambda: 0.05)
    forward, calls, output = _mock_relay(live, monkeypatch, upstream, 4)
    with pytest.raises(RuntimeError, match="closed unexpectedly"):
        await asyncio.wait_for(forward, timeout=2)
    assert calls == [504, 504, 502, 200]
    assert [json.loads(call.args[0]) for call in output.write.call_args_list] == [
        [504, {}], [504, {}], [502, {}], [200, ok],
    ]
    captured = capsys.readouterr()
    for secret in ("private diagnostic", "test-key"):
        assert secret not in captured.out + captured.err


async def test_relay_propagates_external_cancellation_without_reply(live, monkeypatch):
    entered = asyncio.Event()

    async def upstream(request):
        entered.set()
        await asyncio.Event().wait()

    forward, calls, output = _mock_relay(live, monkeypatch, upstream, 1)
    task = asyncio.create_task(forward)
    await asyncio.wait_for(entered.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == [0]
    output.write.assert_not_called()


async def test_relay_only_forwards_known_quota_codes_and_numeric_usage(live, monkeypatch, capsys):
    errors = [
        "private diagnostic", ["private diagnostic"],
        {"error": {"type": "private diagnostic", "code": {"message": "private diagnostic"}},
         "usage": {"prompt_tokens": True, "completion_tokens": -3, "total_tokens": "20",
                   "details": "private diagnostic"}},
        {"error": "private diagnostic", "usage": ["private diagnostic"]},
        {"error": {"code": "unsupported_code"}, "usage": {"total_tokens": 2.5}},
        {"error": {"type": "insufficient_balance", "code": "billing_hard_limit_reached"},
         "usage": {"prompt_tokens": 0, "completion_tokens": 2, "total_tokens": 2,
                   "details": "private diagnostic"}},
    ]
    responses = iter(errors)
    forward, calls, output = _mock_relay(
        live, monkeypatch, lambda request: httpx.Response(429, json=next(responses)), len(errors),
    )
    with pytest.raises(RuntimeError, match="closed unexpectedly"):
        await forward
    assert calls == [429] * len(errors)
    wire = b"".join(call.args[0] for call in output.write.call_args_list)
    captured = capsys.readouterr()
    assert "private diagnostic" not in wire.decode() + captured.out + captured.err
    assert b"unsupported_code" not in wire
    bodies = [json.loads(line)[1] for line in wire.splitlines()]
    assert bodies[:2] == [{}, {}]
    for body in bodies[2:-1]:
        assert not body.get("usage")
    assert bodies[-1]["usage"] == {"prompt_tokens": 0, "completion_tokens": 2, "total_tokens": 2}
    assert bodies[-1]["error"] == errors[-1]["error"]


async def _generate_relayed(live, monkeypatch, reply):
    from app.llm.openai_compat import OpenAICompatProvider

    with monkeypatch.context() as host:
        forward, calls, output = _mock_relay(live, host, lambda request: httpx.Response(200, json=reply), 1)
        with pytest.raises(RuntimeError, match="closed unexpectedly"):
            await forward
    assert calls == [200]
    wire = output.write.call_args.args[0]
    assert b"private diagnostic" not in wire
    status, body = json.loads(wire)

    # Feed the sanitized response to the same client that runs inside Compose.
    url = "https://relay.invalid/v1"
    provider = OpenAICompatProvider(url, "relay-token", "test-model", max_retries=0)
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    async with httpx.AsyncClient(base_url=url, transport=transport) as client:
        provider._client = client
        return await provider.generate([])


@pytest.mark.parametrize(("signal", "expected", "permanent"), [
    ({}, "接口返回错误", True),
    ({"code": "overloaded_error"}, "模型服务繁忙", False),
    ({"type": "insufficient_quota"}, "额度不足", True),
])
async def test_relay_preserves_error_semantics_on_http_200(live, monkeypatch, signal, expected, permanent):
    from app.llm import SchemaValidationError
    from app.llm.usage import RunBudget, track_usage

    reply = {
        "error": {**signal, "message": "private diagnostic"},
        "usage": {"input_tokens": 3, "output_tokens": 5, "detail": "private diagnostic"},
        "metadata": "private diagnostic",
    }
    with track_usage(RunBudget(100)) as meter:
        with pytest.raises(SchemaValidationError, match=expected):
            await _generate_relayed(live, monkeypatch, reply)
        assert meter.permanent_failure is permanent
        assert (meter.prompt_tokens, meter.completion_tokens, meter.budget.used) == (3, 5, 8)


async def test_relay_keeps_answer_text_without_tracing_or_reasoning(live, monkeypatch):
    message = {
        "reasoning_content": "private diagnostic",
        "content": [
            {"type": "reasoning", "text": "private diagnostic"},
            {"type": "text", "text": "订单", "metadata": "private diagnostic"},
            {"type": "output_text", "text": "已发货"},
        ],
    }
    reply = {
        "id": "private diagnostic",
        "choices": [{"message": message, "finish_reason": "stop"}, {"message": {"content": "private diagnostic"}}],
        "usage": {"prompt_tokens": "3", "completion_tokens": 5},
    }
    response = await _generate_relayed(live, monkeypatch, reply)
    assert response.text == "订单已发货"
    assert response.finish_reason == "stop" and response.total_tokens == 8


@pytest.mark.parametrize(("message", "expected"), [
    ({"content": {"value": "private diagnostic"}}, "content"),
    ({"content": [{"type": "text", "text": {"value": "private diagnostic"}}]}, "文本块"),
    ({"content": [{"type": "refusal", "text": "private diagnostic"}]}, "拒绝"),
    ({"tool_calls": [{"arguments": "private diagnostic"}]}, "工具调用"),
])
async def test_relay_keeps_invalid_or_refused_messages_invalid(live, monkeypatch, message, expected):
    from app.llm import SchemaValidationError
    from app.llm.usage import RunBudget, track_usage

    with track_usage(RunBudget(100)) as meter:
        with pytest.raises(SchemaValidationError, match=expected):
            await _generate_relayed(live, monkeypatch, {"choices": [{"message": message}]})
        assert meter.permanent_failure


def test_export_reads_only_public_source_files(live, tmp_path):
    with ZipFile(tmp_path / "delivery.zip", "w") as archive:
        for name in ("src/backend/app.py", "src/frontend/index.html", "src/backend/.env",
                     "src/backend/../../outside", "src/backend/private.key", "docs/report.md"):
            archive.writestr(name, b"sample")
    live.export_sources(tmp_path)
    root = tmp_path / "exported"
    assert sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()) == [
        "src/backend/app.py", "src/frontend/index.html",
    ]


@pytest.mark.parametrize("limit", ["MAX_FILES", "MAX_FILE_BYTES", "MAX_TOTAL_BYTES", "depth"])
def test_export_rejects_oversized_deliveries(live, tmp_path, monkeypatch, limit):
    from app.services import artifacts

    deep = "sub/" * 33 if limit == "depth" else ""
    if not deep:
        monkeypatch.setattr(artifacts, limit, 1)
    with ZipFile(tmp_path / "delivery.zip", "w") as archive:
        archive.writestr("src/backend/" + deep + "app.py", b"app")
        archive.writestr("src/frontend/index.html", b"html")
    with pytest.raises(ValueError):
        live.export_sources(tmp_path)
    assert not (tmp_path / "exported").exists()


def test_export_never_overwrites_an_existing_file(live, tmp_path):
    with ZipFile(tmp_path / "delivery.zip", "w") as archive:
        archive.writestr("src/backend/app.py", b"new")
    original = tmp_path / "work/src/backend/app.py"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        live.export_sources(tmp_path, tmp_path / "work")
    assert original.read_bytes() == b"original"


def test_recover_only_failed_inventory_backend(live, monkeypatch, tmp_path):
    monkeypatch.setattr(live, "ROOT", tmp_path)
    failed = tmp_path / "dist/live/compose-inventory-old"
    failed.mkdir(parents=True)
    root = tmp_path / "new"
    source = failed / "unfinished.zip"
    with ZipFile(source, "w") as archive:
        for name in ("src/backend/app.py", "src/backend/tests/test_api.py", "src/backend/.env",
                     "src/backend/inventory.db", "src/frontend/index.html", "docs/review_report.md"):
            archive.writestr(name, b"example")
    with pytest.raises(ValueError, match="failed inventory"):
        live.previous_backend(failed, root)
    (failed / "failure.json").write_text("{}")
    assert live.previous_backend(failed, root) == sha256(source.read_bytes()).hexdigest()
    assert sorted(p.name for p in root.rglob("*") if p.is_file()) == ["app.py", "test_api.py"]
    compose = Mock()
    project = {"id": "b" * 32, "workspace_path": "/workspace/projects/other"}
    with pytest.raises(ValueError, match="workspace"):
        live.copy_backend(compose, root, project)
    compose.assert_not_called()
    project["workspace_path"] = "/workspace/projects/" + project["id"]
    live.copy_backend(compose, root, project)
    assert compose.call_args.args == ("cp", str(root / "starting/src/backend"),
                                     "backend:" + project["workspace_path"] + "/src/")


async def test_development_timeout_collects_diagnostics_before_stack_teardown(live, monkeypatch, tmp_path):
    entered = asyncio.Event()
    save = AsyncMock()
    monkeypatch.setattr(live, "save_diagnostics", save)
    client = object()

    async def waiting_for_model():
        async with live.preserve_failure(client, tmp_path, [200, 0]):
            entered.set()
            await asyncio.Future()

    task = asyncio.create_task(waiting_for_model())
    await entered.wait()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(task, timeout=0)
    save.assert_awaited_once_with(client, tmp_path, [200, 0])


async def test_diagnostic_failure_preserves_original_exception(live, monkeypatch, tmp_path):
    save = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(live, "save_diagnostics", save)
    async with live.preserve_failure(None, tmp_path, []):
        pass
    save.assert_not_awaited()
    with pytest.raises(RuntimeError, match="generation stopped"):
        async with live.preserve_failure(None, tmp_path, []):
            raise RuntimeError("generation stopped")
    save.assert_awaited_once()


@pytest.mark.parametrize("status", [200, 404])
@pytest.mark.parametrize("estimated", [37, None, True, -1, "37"])
async def test_failure_preserves_task_summary_separately_from_delivery(live, tmp_path, status, estimated):
    def response(request):
        if request.url.path == "/api/projects":
            return httpx.Response(200, json=[{"id": "p"}])
        if request.url.path == "/api/projects/p/tasks":
            return httpx.Response(200, json=[{
                "agent_role": "test", "status": "failed", "error": "failed", "input_data": "private",
            }])
        if request.url.path == "/api/projects/p/runs":
            return httpx.Response(status, json={"items": [
                {"agent_role": "pm", "status": "success"},
                {"agent_role": "test", "status": "timeout", "error": "deadline", "prompt": "private"},
            ]})
        if request.url.path == "/api/projects/p/metrics":
            return httpx.Response(status, json={"total_tokens": 91, "estimated_tokens": estimated,
                                                "runs": [{"prompt": "private"}]})
        assert request.url.path == "/api/projects/p/artifacts/download"
        return httpx.Response(status, content=b"example", headers={"content-type": "application/zip"})

    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        await live.save_diagnostics(client, tmp_path, [502, 200])
    report = json.loads((tmp_path / "failure.json").read_text())
    if status == 200:
        assert report.pop("failed_attempts") == [{"role": "test", "status": "timeout", "error": "deadline"}]
        if estimated == 37:
            assert report.pop("observed_usage") == {"reported_tokens": 91, "estimated_tokens": 37}
    assert report == {
        "model_calls": [502, 200], "tasks": [{"role": "test", "status": "failed", "error": "failed"}],
    }
    assert (tmp_path / "unfinished.zip").exists() == (status == 200)
    assert not (tmp_path / "delivery.zip").exists()


async def test_inventory_scenario_requires_six_business_tests(live, tmp_path):
    def response(request):
        if request.url.path == "/api/projects":
            data = json.loads(request.content)
            assert data["name"] == live.INVENTORY.name and "DB_PATH" in data["requirement"]
            return httpx.Response(201, json={"id": "p"})
        if request.url.path.endswith("/run"):
            return httpx.Response(202)
        if request.url.path.endswith("/events"):
            return httpx.Response(200, json=[{"type": "project_completed", "seq": 8, "payload": {
                "delivery": {"verdict": "APPROVE", "tests": {
                    "sandbox": "local", "report_valid": True, "smoke_only": False, "passed": 5, "failed": 0,
                }},
            }}])
        assert request.url.path.endswith("/runs")
        return httpx.Response(200, json={"items": [
            {"agent_role": role, "model": "test-model", "status": "success"}
            for role in ("pm", "architect", "backend", "frontend", "test", "review", "git")
        ]})

    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        _, path, seq, payload = await live.run_project(client, live.INVENTORY)
        with pytest.raises(RuntimeError, match="acceptance criteria"):
            await live.verify(client, tmp_path, path, seq, payload, "head", sandbox="local", scenario=live.INVENTORY)
    assert not (tmp_path / "evidence.json").exists()


async def test_cancelled_run_identifies_project_without_task_error(live):
    def response(request):
        path = request.url.path
        if path.endswith("/events"):
            return httpx.Response(200, json=[{"seq": 3, "type": "project_cancelled", "payload": None}])
        return httpx.Response(200, json={"id": "cancelled-example", "tasks": [{"error": None}]})

    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        with pytest.raises(RuntimeError, match="project_cancelled for cancelled-example"):
            await live.run_project(client, live.INVENTORY, repair_seconds=10)


@pytest.mark.parametrize("terminal", ["project_completed", "project_failed"])
async def test_manual_repair_waits_once_and_does_not_trigger_billed_retry(live, terminal, monkeypatch):
    first = {"type": "project_failed", "seq": 9, "payload": {"run_tokens": 50, "estimated_tokens": 20}}
    rest = [{"type": "project_started", "seq": 13, "payload": {}},
            {"type": terminal, "seq": 17, "payload": {"run_tokens": 21}}]
    calls = []

    def response(request):
        if request.url.path.endswith("/events"):
            cursor = int(request.url.params["after_seq"])
            return httpx.Response(200, json={0: [first], 10: rest}[cursor])
        if request.method == "POST":
            calls.append(request.url.path)
        return httpx.Response(200, json={"id": "p", "tasks": [{"error": "retest failed"}]})

    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        if terminal == "project_completed":
            _, _, seq, payload = await live.run_project(client, live.INVENTORY, repair_seconds=15)
            assert seq == 17 and payload["run_tokens"] == 21
            assert payload["previous_failure"] == {"seq": 9, "run_tokens": 50, "estimated_tokens": 20}
        else:
            with pytest.raises(RuntimeError, match="retest failed"):
                await live.run_project(client, live.INVENTORY, repair_seconds=15)
    assert calls == ["/api/projects", "/api/projects/p/run"]


async def test_repair_window_expires_without_restart(live, monkeypatch):
    import live_delivery

    def response(request):
        if request.url.path.endswith("/events"):
            return httpx.Response(200, json=[{"seq": 9, "type": "project_failed", "payload": {"run_tokens": 7}}])
        return httpx.Response(200, json={"id": "p"})

    clock = SimpleNamespace(time=Mock(side_effect=[100, 116]))
    monkeypatch.setattr(live_delivery, "asyncio", SimpleNamespace(get_running_loop=lambda: clock))
    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        with pytest.raises(TimeoutError, match="not restarted"):
            await live.run_project(client, live.INVENTORY, repair_seconds=15)


@pytest.mark.parametrize("checksum", [None, "0" * 64])
def test_inventory_replay_checks_zip_before_deployment(live, monkeypatch, tmp_path, checksum):
    import verify_inventory

    receipt = tmp_path / "evidence.json"
    original = json.dumps({"scenario": "inventory", "delivery_sha256": checksum})
    receipt.write_text(original)
    (tmp_path / "delivery.zip").write_bytes(b"changed")
    monkeypatch.setattr(sys, "argv", ["verify_inventory", str(tmp_path)])
    monkeypatch.setattr(verify_inventory, "deployment", lambda root: pytest.fail("launched changed ZIP"))
    with pytest.raises(SystemExit, match="checksum"):
        verify_inventory.main()
    assert receipt.read_text() == original


@pytest.mark.parametrize("fault", [None, "oversold", "ledger", "balance"])
def test_contention_validates_outcomes_each_movement_and_stock(live, monkeypatch, fault):
    import verify_inventory

    def response(request):
        if request.method == "POST":
            return httpx.Response(200, json={})
        if request.url.path.endswith("/moves"):
            rows = [{"delta": -1, "balance": n} for n in range(5)] + [{"delta": 5, "balance": 5}]
            if fault == "ledger":
                rows[3]["balance"] = 4  # Still finishes at zero, but skips a balance.
        else:
            rows = [{"sku": f"REEL-{i}", "stock": 1 if i == 9 and fault == "balance" else 0} for i in range(10)]
        return httpx.Response(200, json=rows)

    def outcomes(client, path, delta, count):
        assert path.endswith("/moves") and delta == -1 and count == 16
        return {200: 6, 409: 10} if fault == "oversold" else {200: 5, 409: 11}

    monkeypatch.setattr(verify_inventory, "withdraw_together", outcomes)
    with httpx.Client(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        if fault:
            with pytest.raises(AssertionError, match="concurrent withdrawals"):
                verify_inventory.check_contention(client)
        else:
            assert verify_inventory.check_contention(client) == {"batches": 10, "accepted": 50, "rejected": 110}


@pytest.mark.parametrize("fault", [None, "wrong_commit", "stale_digest", "changed_bytes", "missing_header"])
async def test_repeated_snapshot_checks_bytes_and_headers(live, fault):
    from base64 import b64encode
    from live_delivery import download_delivery

    calls = 0
    head = "b" * 40
    content = b"PK-example"

    def response(request):
        nonlocal calls
        assert request.url.path == "/api/projects/p/deliveries/17/download"
        calls += 1
        data = content
        headers = {"X-Delivery-Commit": head, "Content-Digest": f"sha-256=:{b64encode(sha256(data).digest()).decode()}:"}
        if calls == 2:
            if fault == "wrong_commit":
                headers["X-Delivery-Commit"] = "a" * 40
            elif fault == "stale_digest":
                headers["Content-Digest"] = "sha-256=:stale:"
            elif fault == "missing_header":
                headers.pop("Content-Digest")
            elif fault == "changed_bytes":
                data += b"changed timestamp"
                headers["Content-Digest"] = f"sha-256=:{b64encode(sha256(data).digest()).decode()}:"
        return httpx.Response(200, content=data, headers=headers)

    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        if fault:
            with pytest.raises(RuntimeError, match="different bytes" if fault == "changed_bytes" else "commit and checksum"):
                await download_delivery(client, "/api/projects/p", 17, head)
        else:
            result = await download_delivery(client, "/api/projects/p", 17, head)
            assert result == (content, sha256(content).hexdigest())
    assert calls == 2

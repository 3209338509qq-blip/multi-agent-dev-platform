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


@pytest.mark.parametrize("value", ["1", "29", "1201", "120.5", "nan", "300\nEXTRA=1"])
def test_smoke_timeout_rejects_invalid_values(live, monkeypatch, value):
    monkeypatch.setenv("MADP_SMOKE_TIMEOUT_SECONDS", value)
    with pytest.raises(SystemExit, match="TIMEOUT"):
        live.model_timeout()


def test_smoke_timeout(live, monkeypatch):
    monkeypatch.delenv("MADP_SMOKE_TIMEOUT_SECONDS", raising=False)
    assert live.model_timeout() == 185
    for value in (30, 390, 600, 1200):
        monkeypatch.setenv("MADP_SMOKE_TIMEOUT_SECONDS", str(value))
        assert live.model_timeout() == value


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

    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: client)
    stream = asyncio.StreamReader()
    stream.feed_data((json.dumps(REQUEST) + "\n").encode() * 5)
    stream.feed_eof()
    output = Mock(drain=AsyncMock())
    calls = []
    with pytest.raises(RuntimeError, match="closed unexpectedly"):
        await live.forward(SimpleNamespace(stdout=stream, stdin=output), "https://upstream.invalid/v1/chat/completions",
                           "test-model", "test-key", calls)
    assert calls == [302, 429, 401, 502, 200]
    wire = b"".join(call.args[0] for call in output.write.call_args_list)
    assert b"test-key" not in wire and b"sensitive" not in wire
    assert b"insufficient_quota" in wire and b"OK" in wire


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
async def test_failure_preserves_task_summary_separately_from_delivery(live, tmp_path, status):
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
        assert request.url.path == "/api/projects/p/artifacts/download"
        return httpx.Response(status, content=b"example", headers={"content-type": "application/zip"})

    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        await live.save_diagnostics(client, tmp_path, [502, 200])
    report = json.loads((tmp_path / "failure.json").read_text())
    if status == 200:
        assert report.pop("failed_attempts") == [{"role": "test", "status": "timeout", "error": "deadline"}]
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

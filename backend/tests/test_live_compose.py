"""Exercise live acceptance boundaries without Docker, billing or any real credentials."""
import asyncio
import json
from pathlib import Path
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

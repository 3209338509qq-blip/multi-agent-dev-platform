"""Exercise snapshot validation and failure cleanup without running Compose."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import httpx
import pytest
import yaml


@pytest.fixture
def stack(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import delivery_stack

    source = tmp_path / "delivery.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("src/backend/app.py", "# checked backend")
        archive.writestr("src/frontend/index.html", "checked page")
    (tmp_path / "evidence.json").write_text(json.dumps({
        "scenario": "booking", "delivery_sha256": sha256(source.read_bytes()).hexdigest(),
    }))
    return delivery_stack


@pytest.mark.parametrize("name", ["evidence.json", "delivery.zip"])
def test_replay_rejects_symlinks_even_when_bytes_match(stack, tmp_path, name):
    path = tmp_path / name
    original = path.rename(tmp_path / "original")
    path.symlink_to(original)
    with pytest.raises(SystemExit, match="regular"):
        stack.read_delivery(tmp_path, "booking")


def test_replay_rejects_changed_archive(stack, tmp_path):
    (tmp_path / "delivery.zip").write_bytes(b"changed")
    with pytest.raises(SystemExit, match="checksum"):
        stack.read_delivery(tmp_path, "booking")


@pytest.mark.parametrize("invalid", [b"[]", b"null", b"false", b"{", b"\xff", b"[" * 2000 + b"]" * 2000])
def test_replay_rejects_invalid_receipts_before_deployment(stack, tmp_path, invalid):
    (tmp_path / "evidence.json").write_bytes(invalid)
    with pytest.raises(SystemExit, match="JSON object.*evidence.json"):
        stack.read_delivery(tmp_path, "booking")


def test_replay_bounds_evidence_before_parsing(stack, tmp_path, monkeypatch):
    from app.services import artifacts

    monkeypatch.setattr(artifacts, "MAX_FILE_BYTES", 32)
    with pytest.raises(SystemExit, match="bounded evidence.json"):
        stack.read_delivery(tmp_path, "booking")


def test_disposable_sqlite_files_are_not_written_to_the_shared_host_tree(stack):
    spec = yaml.safe_load((stack.ROOT / "docker/delivery.compose.yml").read_text())
    api, web = spec["services"]["api"], spec["services"]["web"]
    assert spec["volumes"] == {"ledger": {}}
    assert "name" not in spec
    assert api["volumes"] == ["${DELIVERY_ROOT:?}/src/backend:/work:ro", "ledger:/var/tmp"]
    assert api["environment"]["DB_PATH"] == "/var/tmp/app.db"
    assert all(v.endswith(":ro") for v in web["volumes"])
    assert api["read_only"] and not api.get("ports") and api["networks"] == ["private"]


@pytest.mark.parametrize("timeout", [False, True], ids=["failed-check", "startup-timeout"])
def test_deploys_checked_bytes_and_cleans_up_on_error(stack, tmp_path, monkeypatch, timeout):
    _, data = stack.read_delivery(tmp_path, "booking")
    (tmp_path / "delivery.zip").write_bytes(b"replaced after verification")
    commands = []
    workspaces = []

    def run(command, *, env, **options):
        commands.append(command)
        work = Path(env["DELIVERY_ROOT"])
        assert not (work / "state").exists()
        workspaces.append(work)
        assert (work / "src/backend/app.py").read_text() == "# checked backend"
        assert (work / "src/frontend/index.html").read_text() == "checked page"
        if timeout and "up" in command:
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return subprocess.CompletedProcess(command, 0, stdout="127.0.0.1:12345\n")

    def respond(request):
        assert request.url.path in ("/", "/api/sessions")
        return httpx.Response(200, content=b"checked page" if request.url.path == "/" else b"[]")

    client = httpx.Client
    monkeypatch.setenv("COMPOSE", "test-compose")
    monkeypatch.setattr(stack.subprocess, "run", run)
    monkeypatch.setattr(stack.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    expected = subprocess.TimeoutExpired if timeout else RuntimeError
    with pytest.raises(expected, match="timed out" if timeout else "acceptance failed"):
        with stack.deployment(tmp_path, "booking", data):
            assert not timeout
            raise RuntimeError("acceptance failed")
    first = commands[0]
    assert commands[-1] == first[:first.index("up")] + ["down", "--volumes"]
    assert len(set(workspaces)) == 1 and not workspaces[0].exists()

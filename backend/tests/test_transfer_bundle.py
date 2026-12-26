"""The portable Compose download must be separate, reproducible, and source-only."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml


@pytest.fixture
def bundle(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import transfer_bundle
    return transfer_bundle


def delivery(files):
    original = BytesIO()
    with ZipFile(original, "w") as archive:
        archive.writestr("architecture.md", "not part of the product")
        archive.writestr(".env", "not for redistribution")
        for name in sorted(files):
            archive.writestr(name, "调拨\r\n" + name)
    return original.getvalue()


def test_bundle_is_reproducible_and_has_no_host_bind_mounts(tmp_path, bundle):
    data = delivery(bundle.SOURCES)
    (tmp_path / "delivery.zip").write_bytes(data)
    (tmp_path / "evidence.json").write_text("local model settings")
    digest = bundle.write_bundle(tmp_path, data)
    path = tmp_path / "transfer-compose.zip"
    assert sha256(path.read_bytes()).hexdigest() == digest == bundle.write_bundle(tmp_path, data)
    assert (tmp_path / "delivery.zip").read_bytes() == data
    root = "transfer-compose/"
    with ZipFile(path) as package, ZipFile(BytesIO(data)) as original:
        assert package.testzip() is None
        assert set(package.namelist()) == {root + name for name in bundle.SOURCES | {
            "compose.yaml", "README.md", ".dockerignore", "nginx.conf", "runtime/api.Dockerfile", "runtime/web.Dockerfile",
        }}
        for name in bundle.SOURCES:
            assert package.read(root + name) == original.read(name)
        assert sha256(data).hexdigest().encode() in package.read(root + "README.md")
        spec = yaml.safe_load(package.read(root + "compose.yaml"))
        assert spec["name"].endswith(sha256(data).hexdigest()[:12])
        assert spec["networks"]["private"]["internal"]
        api, web = spec["services"]["api"], spec["services"]["web"]
        assert api["volumes"] == ["stock:/state"] and "volumes" not in web
        assert api["networks"] == ["private"] and "ports" not in api
        assert web["ports"] == ["127.0.0.1:${TRANSFER_PORT:-18083}:8080"]
        for service in (api, web):
            assert service["read_only"] and service["user"] == "10001:10001"
            assert "/api/stock" in service["healthcheck"]["test"][-1]
            dockerfile = package.read(root + service["build"]["dockerfile"])
            assert b"USER 10001:10001" in dockerfile and b"requirements.txt" not in dockerfile


@pytest.mark.parametrize("extra", ["src/.env", "src/backend/../app.py", "src/backend/config.json", None])
def test_unexpected_sources_never_replace_existing_bundle(tmp_path, bundle, extra):
    files = bundle.SOURCES | {extra} if extra else bundle.SOURCES - {"src/frontend/index.html"}
    target = tmp_path / "transfer-compose.zip"
    target.write_bytes(b"previous version")
    with pytest.raises(ValueError, match="four transfer source"):
        bundle.write_bundle(tmp_path, delivery(files))
    assert target.read_bytes() == b"previous version"

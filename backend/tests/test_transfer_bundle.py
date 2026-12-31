"""The portable Compose download must be separate, reproducible, and source-only."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

import pytest
import yaml


@pytest.fixture
def bundle(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import transfer_bundle
    return transfer_bundle


@pytest.fixture
def shared(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import delivery_bundle
    return delivery_bundle


def delivery(files):
    original = BytesIO()
    with ZipFile(original, "w") as archive:
        archive.writestr("architecture.md", "not part of the product")
        archive.writestr(".env", "not for redistribution")
        for name in sorted(files):
            archive.writestr(name, "调拨\r\n" + name)
    return original.getvalue()


@pytest.mark.parametrize("scenario,port,health", [
    ("transfer", 18083, "/api/stock"),
    ("fulfillment", 18085, "/api/stock"),
    ("rental", 18087, "/api/desk"),
    ("ticket", 18089, "/api/desk"),
    ("rail", 18091, "/api/desk"),
    ("dispatch", 18093, "/api/desk"),
])
def test_bundle_is_reproducible_and_has_no_host_bind_mounts(tmp_path, shared, scenario, port, health, monkeypatch):
    data = delivery(shared.SOURCES)
    secret = "temporary-test-credential"
    monkeypatch.setenv("MADP_SMOKE_API_KEY", secret)
    (tmp_path / "delivery.zip").write_bytes(data)
    (tmp_path / "evidence.json").write_text("local model settings")
    (tmp_path / "nginx.conf").write_text("local settings")
    (tmp_path / ".env").write_text("local settings")
    digest = shared.write_bundle(tmp_path, data, scenario)
    path = tmp_path / f"{scenario}-compose.zip"
    assert digest == sha256(path.read_bytes()).hexdigest() == shared.write_bundle(tmp_path, data, scenario)
    assert (tmp_path / "delivery.zip").read_bytes() == data
    root = f"{scenario}-compose/"
    with ZipFile(path) as package, ZipFile(BytesIO(data)) as original:
        assert package.testzip() is None
        assert all(secret.encode() not in package.read(name) for name in package.namelist())
        assert set(package.namelist()) == {root + name for name in shared.SOURCES | {
            "compose.yaml", "README.md", ".dockerignore", "nginx.conf", "runtime/api.Dockerfile", "runtime/web.Dockerfile",
        }}
        for name in shared.SOURCES:
            assert package.read(root + name) == original.read(name)
        manual = package.read(root + "README.md").decode()
        assert sha256(data).hexdigest() in manual
        assert f"127.0.0.1:{port}" in manual and f"{scenario.upper()}_PORT={port + 1}" in manual
        if scenario == "fulfillment":
            assert all(label in manual for label in ("拾单 · 订单履约", "部分退货", "超过可退数量", "全部退货"))
        if scenario == "rental":
            assert all(label in manual for label in (
                "镜场 · 设备租赁", "金额单位为分", "A,B", "2028-02-28", "2028-03-02", "档期冲突",
                "设备未归还", "部分归还", "已结清", "累计已退 6750", "本机功能演示", "设备、租单和归还记录",
            ))
        if scenario == "ticket":
            assert all(label in manual for label in (
                "光幕 · 演出票务", "金额单位为分", "A1,C1", "座位已占用", "换座", "核销",
                "收款 6000", "退款 3000", "净收 3000", "场次、订单和票务流水",
            ))
        if scenario == "rail":
            assert all(label in manual for label in (
                "经纬 · 城际联程", "金额单位为分", "G1,B1,1,3;G2,A2,3,4;G1,B1,4,5", "收款 3100",
                "退 600", "补 600", "退 1500", "版本 5", "累计收款 3700", "累计退款 2100", "净收 1600",
                "车次、联程订单和办理流水",
            ))
        if scenario == "dispatch":
            assert all(label in manual for label in (
                "潮汐 · 冷链联运", "A,1,2;B,2,4;A,4,5", "收款 3360", "退 840", "补 280",
                "退 900", "退 280", "版本 9", "收款 3640", "退款 2020", "净收 1620",
            ))
        assert package.read(root + "nginx.conf") == (shared.ROOT / "docker/delivery.nginx.conf").read_bytes()
        spec = yaml.safe_load(package.read(root + "compose.yaml"))
        assert spec["name"] == f"madp-{scenario}-{sha256(data).hexdigest()[:12]}"
        assert spec["volumes"] == {"stock": {}}
        assert spec["networks"]["private"]["internal"]
        api, web = spec["services"]["api"], spec["services"]["web"]
        assert api["volumes"] == ["stock:/state"] and "volumes" not in web
        assert api["networks"] == ["private"] and "ports" not in api
        assert api["environment"]["DB_PATH"] == "/state/app.db"
        assert api["command"][-2:] == ["--workers", "2"]
        assert web["ports"] == [f"127.0.0.1:${{{scenario.upper()}_PORT:-{port}}}:8080"]
        for service in (api, web):
            assert "env_file" not in service and "secrets" not in service
            assert service["read_only"] and service["user"] == "10001:10001"
            assert service["cap_drop"] == ["ALL"] and "no-new-privileges:true" in service["security_opt"]
            assert f"127.0.0.1:8080{health}" in service["healthcheck"]["test"][-1]
            dockerfile = package.read(root + service["build"]["dockerfile"])
            assert b"USER 10001:10001" in dockerfile and b"requirements.txt" not in dockerfile
        api_base = (shared.ROOT / "docker/test.Dockerfile").read_bytes().rstrip()
        assert package.read(root + "runtime/api.Dockerfile").startswith(api_base)


@pytest.mark.parametrize("extra", ["src/.env", "src/backend/../app.py", "src/backend/config.json", None])
def test_unexpected_sources_never_replace_existing_bundle(tmp_path, bundle, extra):
    files = bundle.SOURCES | {extra} if extra else bundle.SOURCES - {"src/frontend/index.html"}
    target = tmp_path / "transfer-compose.zip"
    target.write_bytes(b"previous version")
    with pytest.raises(ValueError, match="four transfer source"):
        bundle.write_bundle(tmp_path, delivery(files))
    assert target.read_bytes() == b"previous version"


def test_each_scenario_has_its_own_package_and_volume_namespace(tmp_path, shared, bundle):
    data = delivery(shared.SOURCES)
    legacy = bundle.write_bundle(tmp_path, data)
    assert legacy == shared.write_bundle(tmp_path, data, "transfer")
    order = shared.write_bundle(tmp_path, data, "fulfillment")
    rental = shared.write_bundle(tmp_path, data, "rental", example=True)
    ticket = shared.write_bundle(tmp_path, data, "ticket")
    rail = shared.write_bundle(tmp_path, data, "rail")
    dispatch = shared.write_bundle(tmp_path, data, "dispatch")
    digests = {"transfer": legacy, "fulfillment": order, "rental": rental, "ticket": ticket,
               "rail": rail, "dispatch": dispatch}
    assert len(set(digests.values())) == len(digests)
    namespaces = set()
    for scenario, digest in digests.items():
        path = tmp_path / f"{scenario}-compose.zip"
        assert sha256(path.read_bytes()).hexdigest() == digest
        with ZipFile(path) as package:
            root = f"{scenario}-compose/"
            spec = yaml.safe_load(package.read(root + "compose.yaml"))
            namespaces.add(spec["name"])
            manual = package.read(root + "README.md").decode()
            assert ("改进版示例" in manual) == (scenario == "rental")
            assert ("原始交付" in manual) == (scenario != "rental")
    assert len(namespaces) == len(digests)
    # A packaged demo is not a source delivery, even if it contains the four
    # expected filenames inside its own directory.
    for source, target in (("fulfillment", "rental"), ("ticket", "rail"), ("rail", "rail"), ("rail", "dispatch")):
        wrong = (tmp_path / f"{source}-compose.zip").read_bytes()
        with pytest.raises(ValueError, match=f"four {target} source"):
            shared.write_bundle(tmp_path, wrong, target)
        assert sha256((tmp_path / f"{target}-compose.zip").read_bytes()).hexdigest() == digests[target]


@pytest.mark.parametrize("scenario", ["../fulfillment", "booking", "FULFILLMENT", "", None, []])
def test_bundle_uses_only_known_demo_names(tmp_path, shared, scenario):
    with pytest.raises(ValueError, match="scenario"):
        shared.write_bundle(tmp_path, b"", scenario)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("problem", ["empty", "link", "duplicate", "extra", "truncated", "oversize", "count", "total"])
@pytest.mark.parametrize("scenario", ["fulfillment", "rail", "dispatch"])
def test_invalid_delivery_does_not_replace_valid_package(tmp_path, shared, monkeypatch, problem, scenario):
    from app.services import artifacts

    source = BytesIO()
    app = "src/backend/app.py"
    with ZipFile(source, "w") as archive:
        for name in shared.SOURCES - {app}:
            archive.writestr(name, "file")
        info = ZipInfo(app)
        if problem == "link":
            info.external_attr = 0o120777 << 16
        archive.writestr(info, "   " if problem == "empty" else "sample")
        if problem == "duplicate":
            with pytest.warns(UserWarning, match="Duplicate"):
                archive.writestr(app, "other")
        if problem == "total":
            archive.writestr("docs/review.md", "x" * 1200, compress_type=ZIP_DEFLATED)
        if problem == "extra":
            archive.writestr("src/backend/.env", "private")
    if problem == "oversize":
        monkeypatch.setattr(artifacts, "MAX_FILE_BYTES", 5)
    if problem == "count":
        monkeypatch.setattr(artifacts, "MAX_FILES", 3)
    if problem == "total":
        monkeypatch.setattr(artifacts, "MAX_TOTAL_BYTES", 1000)
    data = source.getvalue()
    if problem == "total":
        # Compressed bytes fit even when the uncompressed payload exceeds the limit.
        assert len(data) < 2000
    elif problem == "truncated":
        data = data[:-16]
    target = tmp_path / f"{scenario}-compose.zip"
    target.write_bytes(b"last good version")
    with pytest.raises(BadZipFile if problem == "truncated" else ValueError):
        shared.write_bundle(tmp_path, data, scenario)
    assert target.read_bytes() == b"last good version"
    assert list(tmp_path.iterdir()) == [target]


def test_failed_write_removes_staging_file_and_keeps_existing_output(tmp_path, shared, monkeypatch):
    data = delivery(shared.SOURCES)
    target = tmp_path / "fulfillment-compose.zip"
    target.write_bytes(b"previous package")
    write = ZipFile.writestr

    def fail_after_first(self, *args, **kwargs):
        if self.namelist():
            raise OSError("no space left")
        return write(self, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "writestr", fail_after_first)
    with pytest.raises(OSError, match="no space left"):
        shared.write_bundle(tmp_path, data, "fulfillment")
    assert target.read_bytes() == b"previous package"
    assert list(tmp_path.iterdir()) == [target]

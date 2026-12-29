"""Keep the reviewed sample separate from model receipts, secrets and local databases."""
from hashlib import sha256
from importlib import import_module
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest


@pytest.fixture(params=["fulfillment", "rental", "ticket", "rail"])
def example(tmp_path, monkeypatch, request):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "scripts"))
    import delivery_example as demo
    scenario = request.param
    sample = tmp_path / "sample"
    for name in demo.SOURCES:
        destination = sample / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "examples" / scenario / name, destination)
    return demo, sample, scenario


def test_reviewed_package_is_reproducible_and_only_includes_tracked_sources(example, tmp_path):
    demo, root, scenario = example
    health, verify_application = demo.EXAMPLES[scenario]
    assert health == ("/api/dashboard" if scenario == "fulfillment" else "/api/desk")
    assert verify_application is import_module(f"verify_{scenario}").verify_application
    source = demo.source_zip(root)
    db = "orders" if scenario == "fulfillment" else scenario
    for name in (".env", f"{db}.db", f"{db}.db-wal", f"{db}.db-shm"):
        (root / "src/backend" / name).write_bytes(b"do not copy this")
    (root / "src/backend/app.py").touch()
    assert demo.source_zip(root) == source
    digest = demo.write_bundle(tmp_path, source, scenario, example=True)
    output = tmp_path / f"{scenario}-compose.zip"
    assert sha256(output.read_bytes()).hexdigest() == digest
    with ZipFile(BytesIO(source)) as original, ZipFile(output) as result:
        assert set(original.namelist()) == demo.SOURCES
        assert result.testzip() is None
        for name in demo.SOURCES:
            assert result.read(f"{scenario}-compose/" + name) == (root / name).read_bytes()
        readme = result.read(f"{scenario}-compose/README.md").decode()
        assert "改进版示例" in readme and "原始交付" not in readme
        assert sha256(source).hexdigest() in readme
    assert digest == demo.write_bundle(tmp_path, source, scenario, example=True)
    assert digest != demo.write_bundle(tmp_path, source, scenario)
    with pytest.raises(ValueError, match="changed"):
        demo.verify(output, digest, tmp_path, scenario)


@pytest.mark.parametrize("symlink", ["src/frontend", "src/backend/app.py"])
def test_example_rejects_linked_files_and_parent_directories(example, symlink):
    demo, root, scenario = example
    file = root / symlink
    moved = file.rename(root / "other")
    file.symlink_to(moved, target_is_directory=moved.is_dir())
    with pytest.raises(ValueError, match="Invalid example source"):
        demo.source_zip(root)


def test_checked_in_example_works_in_a_clean_backend(example):
    # Start a separate interpreter: the sample and platform both import 'app'.
    _, root, _ = example
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                    "-o", "asyncio_default_fixture_loop_scope=function", "tests/test_app.py"],
                   cwd=root / "src/backend", timeout=60, check=True)

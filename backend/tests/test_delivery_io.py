"""Regression tests for workspace writes, streaming revision checks and text patches."""
from hashlib import sha256
import os
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.services import artifacts, deliveries, workspace_files


def test_workspace_revision_preserves_sorted_paths_and_streams_source(tmp_path, monkeypatch):
    root = tmp_path / "projects/demo"
    (root / "src/a").mkdir(parents=True)
    files = {
        "src/a/empty": b"", "src/a.py": b"abc" * 100_000, "src/数据.txt": "你好".encode(),
        "src/cache.sqlite": b"omit", "README.md": b"omit",
    }
    for name, contents in files.items():
        (root / name).write_bytes(contents)
    expected = sha256()
    for name in ["src/a.py", "src/a/empty", "src/数据.txt"]:
        expected.update(name.encode() + b"\0" + sha256(files[name]).digest())
    assert artifacts.source_revision({k: v for k, v in files.items() if not k.endswith(".sqlite")}) == expected.hexdigest()

    def reject_whole_read(*args):
        pytest.fail("workspace revision should not load complete source files into memory")

    monkeypatch.setattr(artifacts, "_read_file", reject_whole_read)
    assert artifacts.workspace_revision(tmp_path, "demo") == expected.hexdigest()


def test_download_rejects_file_changed_mid_read(tmp_path, monkeypatch):
    root = tmp_path / "projects/demo"
    root.mkdir(parents=True)
    page = root / "page.html"
    page.write_bytes(b"a" * 100_000)
    read = os.read

    def edit_during_read(fd, count):
        chunk = read(fd, count)
        if chunk.startswith(b"a"):
            page.write_bytes(b"b" * 100_001)
        return chunk

    monkeypatch.setattr(os, "read", edit_during_read)
    with pytest.raises(HTTPException) as error:
        artifacts.artifacts(tmp_path, "demo", root, "download", "page.html")
    assert error.value.status_code == 409


@pytest.mark.parametrize("existing", [False, True])
def test_report_write_failure_never_publishes_partial_content(tmp_path, monkeypatch, existing):
    file = tmp_path / "report.md"
    if existing:
        file.write_text("old report")
    fdopen = os.fdopen

    class PartialWrite:
        def __init__(self, fd, mode):
            self.stream = fdopen(fd, mode)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def write(self, data):
            self.stream.write(data[:1])
            raise OSError("disk full")

        def __getattr__(self, name):
            return getattr(self.stream, name)

    monkeypatch.setattr(os, "fdopen", PartialWrite)
    with pytest.raises(OSError, match="disk full"):
        workspace_files.write_text(tmp_path, Path("report.md"), "new report")
    assert list(tmp_path.iterdir()) == ([file] if existing else [])
    if existing:
        assert file.read_text() == "old report"


def test_patches_use_utf8_byte_budgets_and_literal_line_endings(monkeypatch):
    line = "abc\u2028def\rghi\n"
    patch = deliveries.compare({}, {"x": line.encode()})["files"][0]["patch"]
    assert "+" + line in patch and "No newline" not in patch
    monkeypatch.setattr(deliveries, "PATCH_LIMIT", 63)
    monkeypatch.setattr(deliveries, "PATCH_BUDGET", 100)
    rows = deliveries.compare({}, {name: ("你" * 200).encode() for name in "xyz"})["files"]
    lengths = [len((row["patch"] or "").encode()) for row in rows]
    assert max(lengths) <= 63 and sum(lengths) <= 100
    assert all(row["truncated"] and "�" not in (row["patch"] or "") for row in rows)

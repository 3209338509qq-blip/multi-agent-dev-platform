"""Read-only project deliverables. Never follow workspace symlinks."""
from hashlib import sha256
import io
import os
import re
import stat
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException

MAX_FILES = 1000
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_PREVIEW_BYTES = 256 * 1024
EXCLUDED = {"node_modules", "__pycache__", "venv", "dist", "build"}


def allowed(parts):
    # Inventory and direct reads must agree, even on case-insensitive volumes.
    private_suffixes = (
        ".pem", ".key", ".pyc", ".log", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3",
        ".db-wal", ".db-shm", ".db-journal", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal",
        ".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal",
    )
    return all(
        p and not p.startswith(".") and "\\" not in p and "\x00" not in p
        and p.lower() not in EXCLUDED
        and not p.lower().endswith(private_suffixes)
        for p in parts
    )


@contextmanager
def project_root(workspace_root: str, project_id: str, workspace_path: str):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", project_id):
        raise HTTPException(403, "Invalid project workspace")
    configured = Path(os.path.abspath(workspace_root))
    base = configured.resolve()
    relative = Path("projects") / project_id
    # The DB is not authority to expose arbitrary host paths.
    if Path(os.path.abspath(workspace_path)) not in (configured / relative, base / relative):
        raise HTTPException(403, "Project workspace is outside configured location")
    fds = []
    try:
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        fds.append(fd)
        for part in ("projects", project_id):
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            fds.append(fd)
        yield fd
    except FileNotFoundError:
        raise HTTPException(404, "Project workspace or file not found")
    except OSError:
        raise HTTPException(403, "Workspace entry is not accessible")
    finally:
        for fd in reversed(fds):
            os.close(fd)


@contextmanager
def open_file(root, path):
    parts = path.split("/")
    if not allowed(parts):
        raise HTTPException(403, "Invalid or excluded artifact path")
    fds = []
    try:
        fd = root
        for part in parts[:-1]:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            fds.append(fd)
        parent = fd
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        fds.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise HTTPException(403, "Only regular files are available")
        yield fd
        # A download or source digest must not combine two revisions of the same file.
        current = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        if (not os.path.samestat(info, current) or current.st_nlink != 1
                or info.st_size != current.st_size or info.st_mtime_ns != current.st_mtime_ns
                or info.st_ctime_ns != current.st_ctime_ns):
            raise HTTPException(409, "文件读取期间发生变化，请刷新后重试")
    finally:
        for fd in reversed(fds):
            os.close(fd)


def inventory(root, *, source_only=False):
    files = []
    total = 0

    def walk(fd, prefix="", depth=0):
        nonlocal total
        if depth > 32:
            raise HTTPException(413, "Artifact tree is too deep")
        for name in sorted(os.listdir(fd)):
            if source_only and not prefix and name != "src":
                continue
            if not allowed([name]):
                continue
            path = prefix + name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    walk(child, path + "/", depth + 1)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                total += info.st_size
                if len(files) >= MAX_FILES or info.st_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                    raise HTTPException(413, "Artifact size or file count limit exceeded")
                files.append({"path": path, "size": info.st_size})
    walk(root)
    return files


def preview(path: str, data: bytes) -> dict:
    if len(data) > MAX_PREVIEW_BYTES:
        raise HTTPException(413, "Preview exceeds 256 KiB")
    try:
        content = data.decode("utf-8")
        if "\x00" in content:
            raise ValueError()
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(415, "Only UTF-8 text can be previewed")
    return {"path": path, "content": content, "size": len(data)}


def _chunks(root, path, limit) -> Iterator[bytes]:
    if path.count("/") > 32:
        raise HTTPException(413, "Artifact tree is too deep")
    with open_file(root, path) as fd:
        size = 0
        while chunk := os.read(fd, min(65536, limit + 1 - size)):
            size += len(chunk)
            if size > limit:
                raise HTTPException(413, "Preview exceeds 256 KiB" if limit == MAX_PREVIEW_BYTES
                                    else "Artifact file limit exceeded")
            yield chunk


def _read_file(root, path, limit):
    return b"".join(_chunks(root, path, limit))


def artifacts(workspace_root, project_id, workspace_path, mode, path=""):
    with project_root(workspace_root, project_id, workspace_path) as root:
        if mode == "preview":
            data = _read_file(root, path, MAX_PREVIEW_BYTES)
            return {**preview(path, data), "revision": sha256(data).hexdigest()}
        if mode == "download":
            return _read_file(root, path, MAX_FILE_BYTES)
        files = inventory(root)
        if mode == "list":
            return {"files": files}
        if mode == "snapshot":
            return dict(_contents(root, files))
        files.sort(key=lambda item: item["path"])
        return archive(_contents(root, files))


def archive(entries: Iterable[tuple[str, bytes]]) -> bytes:
    """Write ordered, pre-validated files without host-specific metadata or download time."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            bundle.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


def _contents(root, files):
    total = 0
    for item in files:
        data = _read_file(root, item["path"], MAX_FILE_BYTES)
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise HTTPException(413, "Artifact total limit exceeded")
        yield item["path"], data


def copy_sources(workspace: Path, destination: Path) -> None:
    """Materialize only files that contribute to the deliverable source revision."""
    from app.services.workspace_files import create_binary

    root = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name, data in _contents(root, inventory(root, source_only=True)):
            create_binary(destination, Path(name), data)
    finally:
        os.close(root)


def _source_digest(ordered: Iterable[tuple[str, bytes]]) -> str:
    digest = sha256()
    for name, fingerprint in ordered:
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(fingerprint)
    return digest.hexdigest()


def source_revision(files: dict[str, bytes]) -> str:
    """Identify the exact exportable source paths and bytes independent of traversal order."""
    return _source_digest((name, sha256(files[name]).digest()) for name in sorted(files) if name.startswith("src/"))


def _source_hashes(root) -> Iterator[tuple[str, bytes]]:
    # Sorting complete paths preserves historical digests (e.g. src/a.py precedes src/a/b).
    total = 0
    for name in sorted(item["path"] for item in inventory(root, source_only=True) if item["path"].startswith("src/")):
        digest = sha256()
        for chunk in _chunks(root, name, MAX_FILE_BYTES):
            total += len(chunk)
            if total > MAX_TOTAL_BYTES:
                raise HTTPException(413, "Artifact total limit exceeded")
            digest.update(chunk)
        yield name, digest.digest()


def workspace_revision(workspace_root, project_id: str) -> str:
    path = os.path.join(workspace_root, "projects", project_id)
    with project_root(workspace_root, project_id, path) as root:
        return _source_digest(_source_hashes(root))

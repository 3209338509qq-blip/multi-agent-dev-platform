"""File operations under a trusted root. Never truncate before validating the open file."""
from contextlib import ExitStack, contextmanager, suppress
import hashlib
import os
from pathlib import Path
import secrets
import stat


@contextmanager
def _parent(root: Path, relative: Path, create: bool):
    """Keep directory traversal and final rename/unlink anchored to the same directory."""
    if relative.is_absolute() or not relative.parts or ".." in relative.parts or root.is_symlink():
        raise OSError("Invalid workspace path")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    if os.name != "posix":
        target = root.resolve() / relative
        if target.resolve() != target:
            raise OSError("Invalid workspace path")
        if create:
            target.parent.mkdir(parents=True, exist_ok=True)
        yield None, target
        return
    with ExitStack() as stack:
        directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(root, directory)
        stack.callback(os.close, parent)
        for part in relative.parts[:-1]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, dir_fd=parent)
            parent = os.open(part, directory, dir_fd=parent)
            stack.callback(os.close, parent)
        yield parent, Path(relative.name)


@contextmanager
def _regular_at(parent, name, *, writable=False, create=False):
    flags = (os.O_RDWR if writable else os.O_RDONLY) | (os.O_CREAT if create else 0)
    flags |= (os.O_NOFOLLOW | os.O_NONBLOCK) if os.name == "posix" else os.O_BINARY
    fd = os.open(name, flags, 0o644, dir_fd=parent)
    with os.fdopen(fd, "r+b" if writable else "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Expected a regular file with a single link")
        yield stream


@contextmanager
def regular_file(root: Path, relative: Path):
    with _parent(root, relative, False) as (parent, name):
        with _regular_at(parent, name) as stream:
            yield stream


def _check_identity(parent, name, prior: os.stat_result) -> None:
    current = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if (not os.path.samestat(prior, current) or current.st_nlink != 1 or prior.st_size != current.st_size
            or prior.st_mtime_ns != current.st_mtime_ns or prior.st_mode != current.st_mode):
        raise ValueError("文件已被修改或替换")


def _verify(parent, name, expected: str, written: os.stat_result | None = None) -> os.stat_result:
    data = expected.encode()
    with _regular_at(parent, name, writable=True) as stream:
        info = os.fstat(stream.fileno())
        if stream.read(len(data) + 1) != data:
            raise ValueError("源码在生成期间已变化")
    if written is not None:
        _check_identity(parent, name, written)
    return info


def _install(parent, name: Path, data: bytes, expected: str | os.stat_result | None,
             written: os.stat_result | None = None) -> os.stat_result:
    # Finish writing before touching the destination, even on a short write or a full disk.
    temp = name.with_name(".madp-" + secrets.token_hex(16))
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644 if expected is None else 0o600,
                 dir_fd=parent)
    moved = False
    try:
        with os.fdopen(fd, "wb") as stream:
            if stream.write(data) != len(data):
                raise OSError("Incomplete write")
            stream.flush()
            if expected is not None:
                original = _verify(parent, name, expected, written) if isinstance(expected, str) else expected
                if os.name == "posix":
                    os.fchmod(fd, original.st_mode & 0o777)
            info = os.fstat(fd)
        _check_identity(parent, temp, info)
        if expected is None:
            # link() publishes only if the name is still free. Never replace a late addition.
            os.link(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
        else:
            _check_identity(parent, name, original)
            os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
            moved = True
        return info
    finally:
        if not moved:
            with suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=parent)


def create_binary(root: Path, relative: Path, data: bytes) -> None:
    """Install an exported file without replacing another path in the new workspace."""
    with _parent(root, relative, True) as (parent, name):
        _install(parent, name, data, None)


class FileChanged(ValueError):
    """The workspace no longer matches the file the user saw."""


def write_bytes(root: Path, relative: Path, data: bytes, *, create: bool = True,
                expected_revision: str | None = None) -> None:
    """Check the viewed revision, then recheck file identity immediately before replacement."""
    from app.services.artifacts import MAX_FILE_BYTES

    try:
        with _parent(root, relative, create and expected_revision in (None, "missing")) as (parent, name):
            original = None
            try:
                with _regular_at(parent, name) as existing:
                    original = os.fstat(existing.fileno())
                    if expected_revision is not None:
                        if expected_revision == "missing" or original.st_size > MAX_FILE_BYTES:
                            raise FileChanged()
                        if hashlib.file_digest(existing, "sha256").hexdigest() != expected_revision:
                            raise FileChanged()
            except FileNotFoundError:
                if not create or expected_revision not in (None, "missing"):
                    raise
            # _install uses a no-clobber link for absent targets, including late creations.
            try:
                _install(parent, name, data, original)
            except (ValueError, FileExistsError) as exc:
                raise FileChanged() from exc
    except FileNotFoundError as exc:
        if expected_revision is not None:
            raise FileChanged() from exc
        raise


def write_text(root: Path, relative: Path, text: str, *, create=True, expected: str | None = None, exclusive=False):
    data = text.encode("utf-8")
    with _parent(root, relative, create) as (parent, name):
        if exclusive or expected is not None:
            return _install(parent, name, data, expected)
        with _regular_at(parent, name, writable=True, create=create) as stream:
            stream.write(data)
            stream.truncate()


def undo_write(root: Path, relative: Path, content: str, previous: str | None, written: os.stat_result):
    """Only undo the exact file installed by this batch, never a later local replacement."""
    with _parent(root, relative, False) as (parent, name):
        if previous is None:
            current = _verify(parent, name, content, written)
            _check_identity(parent, name, current)
            os.unlink(name, dir_fd=parent)
        else:
            _install(parent, name, previous.encode(), content, written)


def read_sources(workspace: Path, subdir: str, limit: int) -> tuple[dict[str, str], list[str]]:
    """Bound model context, prune dependency trees and ignore private or linked files."""
    from app.services.artifacts import allowed

    workspace = workspace.resolve()
    base = workspace / "src" / subdir
    if base.resolve() != base:
        raise ValueError("源码目录不能经过符号链接")
    sources, omitted = {}, []
    extensions = {".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".md",
                  ".txt", ".toml", ".json", ".yml", ".yaml", ".vue", ".sql"}
    for folder, dirs, filenames in os.walk(base):
        dirs[:] = sorted(d for d in dirs if allowed([d]) and not (Path(folder) / d).is_symlink())
        for name in sorted(filenames):
            path = Path(folder) / name
            if not allowed([name]) or path.suffix.lower() not in extensions:
                continue
            label = path.relative_to(base).as_posix()
            if len(sources) + len(omitted) >= 300:
                omitted.append("其余文件超过数量上限")
                return sources, omitted
            try:
                with regular_file(workspace, path.relative_to(workspace)) as stream:
                    content = stream.read(limit * 4 + 1).decode("utf-8")
                if len(content) > limit or "\0" in content:
                    omitted.append(label)
                    continue
            except (OSError, UnicodeError):
                omitted.append(label)
                continue
            sources[label] = content
            limit -= len(content)
    return sources, omitted

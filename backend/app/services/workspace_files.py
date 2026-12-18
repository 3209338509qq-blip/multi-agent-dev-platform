"""File operations under a trusted root. Never truncate before validating the open file."""
from contextlib import ExitStack, contextmanager, suppress
import os
from pathlib import Path
import stat


@contextmanager
def regular_file(root: Path, relative: Path, *, writable=False, create=False, exclusive=False):
    if relative.is_absolute() or not relative.parts or ".." in relative.parts or root.is_symlink():
        raise OSError("Invalid workspace path")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    flags = (os.O_RDWR if writable else os.O_RDONLY) | (os.O_CREAT if create else 0)
    if exclusive:
        flags |= os.O_CREAT | os.O_EXCL
    with ExitStack() as stack:
        if os.name == "posix":
            directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            parent = os.open(root, directory)
            stack.callback(os.close, parent)
            for part in relative.parts[:-1]:
                if create:
                    with suppress(FileExistsError):
                        os.mkdir(part, dir_fd=parent)
                parent = os.open(part, directory, dir_fd=parent)
                stack.callback(os.close, parent)
            fd = os.open(relative.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644, dir_fd=parent)
        else:
            target = root.resolve() / relative
            if target.resolve() != target:
                raise OSError("Invalid workspace path")
            if create:
                target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, flags | os.O_BINARY, 0o644)
        stream = stack.enter_context(os.fdopen(fd, "r+b" if writable else "rb"))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Expected a regular file with a single link")
        yield stream


def write_text(root: Path, relative: Path, text: str, *, create=True, expected: str | None = None, exclusive=False):
    data = text.encode("utf-8")
    with regular_file(root, relative, writable=True, create=create, exclusive=exclusive) as stream:
        if expected is not None:
            previous = expected.encode("utf-8")
            if stream.read(len(previous) + 1) != previous:
                raise ValueError("源码在生成期间已变化")
            stream.seek(0)
        stream.write(data)
        stream.truncate()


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

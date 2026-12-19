"""Read immutable delivery evidence. No checkout, worktree writes or arbitrary refs."""
from __future__ import annotations

import asyncio
import difflib
from hashlib import sha256
import io
import os
from pathlib import Path
import re
import zipfile

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event
from app.services import artifacts
from app.services.event_types import PROJECT_COMPLETED

OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
MAX_TREE = 2 * 1024 * 1024
PATCH_LIMIT = 64 * 1024
PATCH_BUDGET = 512 * 1024


async def delivery_commit(db: AsyncSession, project_id: str, seq: int | None) -> str | None:
    """Only a completed event from this project can authorize an object read."""
    query = select(Event).where(Event.project_id == project_id, Event.type == PROJECT_COMPLETED)
    if seq is not None:
        if not 0 < seq < 2**63:
            raise HTTPException(422, "交付记录编号超出范围")
        query = query.where(Event.id == seq)
    event = await db.scalar(query.order_by(Event.id.desc()).limit(1))
    if not event and seq is not None:
        raise HTTPException(404, "未找到该项目的成功交付记录")
    payload = event.payload if event else None
    evidence = (payload or {}).get("delivery")
    if seq is None and evidence is None:
        return None  # Pre-versioning projects can still publish their workspace.
    commit = evidence.get("commit") if isinstance(evidence, dict) else None
    if not isinstance(commit, str) or not OID.fullmatch(commit):
        raise HTTPException(409, "该次交付未记录有效的 Git 提交")
    return commit


async def _git(repo: Path, *args: str, limit: int, data: bytes = b"") -> bytes:
    git_dir = repo / ".git"
    if not git_dir.is_dir() or git_dir.is_symlink():
        raise HTTPException(409, "项目没有可读取的本地 Git 历史")
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TMPDIR") if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_LAZY_FETCH="1",
               GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", LC_ALL="C")
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "--no-replace-objects", "--git-dir=.git", *args,
            cwd=repo, env=env, stdin=asyncio.subprocess.PIPE if data else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as exc:
        raise HTTPException(503, "无法启动 Git，请检查安装和项目目录") from exc
    output = bytearray()
    try:
        async with asyncio.timeout(15):
            # Batch input is bounded by the file count. Read while Git consumes it.
            # ls-tree can exit before uvloop returns control. Never write an
            # empty buffer to a transport already closed by a short-lived process.
            if data:
                proc.stdin.write(data)
                proc.stdin.close()
            while chunk := await proc.stdout.read(65536):
                output.extend(chunk)
                if len(output) > limit:
                    raise HTTPException(413, "历史版本超出读取上限")
            if await proc.wait():
                raise HTTPException(409, "本地 Git 提交不可用，可能已被清理")
    except TimeoutError as exc:
        raise HTTPException(504, "读取本地 Git 历史超时") from exc
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.communicate()
    return bytes(output)


async def inventory(repo: Path, commit: str) -> dict[str, tuple[bytes, int]]:
    """Map exportable paths to blob IDs and sizes without reading blob contents."""
    if not OID.fullmatch(commit):
        raise HTTPException(409, "无效提交")
    raw = await _git(repo, "ls-tree", "-rlz", commit, limit=MAX_TREE)
    entries = {}
    total = 0
    for row in raw.split(b"\0"):
        if not row:
            continue
        metadata, _, filename = row.partition(b"\t")
        mode, kind, oid, size = metadata.split()
        if mode not in (b"100644", b"100755") or kind != b"blob":
            continue  # no symlinks or submodules
        try:
            name = filename.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(409, "交付包含无法读取的文件名") from exc
        if not artifacts.allowed(name.split("/")):
            continue
        count = int(size)
        total += count
        if (len(entries) >= artifacts.MAX_FILES or name.count("/") > 32
                or count > artifacts.MAX_FILE_BYTES or total > artifacts.MAX_TOTAL_BYTES):
            raise HTTPException(413, "历史版本超过成果文件数量或大小限制")
        entries[name] = (oid, count)
    return entries


async def snapshot(repo: Path, commit: str, *, path: str | None = None, preview=False) -> dict[str, bytes]:
    entries = await inventory(repo, commit)
    if path is not None:
        # Match a literal path from this commit. Never pass user paths to Git as refs or pathspecs.
        if path not in entries:
            raise HTTPException(404, "该交付版本中没有此文件")
        if preview and entries[path][1] > artifacts.MAX_PREVIEW_BYTES:
            raise HTTPException(413, "Preview exceeds 256 KiB")
        entries = {path: entries[path]}
    if not entries:
        return {}
    total = sum(size for _, size in entries.values())
    request = b"".join(oid + b"\n" for oid, _ in entries.values())
    stream = io.BytesIO(await _git(repo, "cat-file", "--batch", data=request, limit=total + 128 * len(entries)))
    files = {}
    for name, (oid, size) in entries.items():
        if stream.readline() != oid + b" blob " + str(size).encode() + b"\n":
            raise HTTPException(409, "历史版本缺少文件对象")
        files[name] = stream.read(size)
        if stream.read(1) != b"\n":
            raise HTTPException(409, "历史版本文件不完整")
    return files


def archive(files: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return output.getvalue()


def compare(before: dict[str, bytes], after: dict[str, bytes], *, workspace: bool = False) -> dict:
    files = []
    remaining = PATCH_BUDGET
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path):
            continue
        status = "added" if path not in before else "deleted" if path not in after else "modified"
        row = dict(path=path, status=status, patch=None, binary=False, truncated=False)
        if workspace:
            row["workspace_revision"] = sha256(after[path]).hexdigest() if path in after else "missing"
        files.append(row)
        left, right = before.get(path, b""), after.get(path, b"")
        if b"\0" in left or b"\0" in right:
            row["binary"] = True
            continue
        if not remaining or max(len(left), len(right)) > artifacts.MAX_PREVIEW_BYTES:
            row["truncated"] = True
            continue
        try:
            old, new = [value.decode().splitlines(keepends=True) for value in (left, right)]
        except UnicodeDecodeError:
            row["binary"] = True
            continue
        # Avoid quadratic line matching on large, repetitive generated files.
        if len(old) * len(new) > 4_000_000:
            row["truncated"] = True
            continue
        lines = difflib.unified_diff(old, new, "a/" + path, "b/" + path)
        patch = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                        for line in lines)
        cap = min(PATCH_LIMIT, remaining)
        row["patch"] = patch[:cap]
        row["truncated"] = len(patch) > cap
        remaining -= len(row["patch"])
    return {"files": files}

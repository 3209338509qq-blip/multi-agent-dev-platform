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
Blob = tuple[bytes, int]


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
    payload = event.payload if event and event.payload is not None else {}
    if not isinstance(payload, dict):
        raise HTTPException(409, "无法读取交付记录")
    if seq is None and "delivery" not in payload:
        return None  # Pre-versioning projects can still publish their workspace.
    evidence = payload.get("delivery")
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


async def inventory(repo: Path, commit: str) -> dict[str, Blob]:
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
        # ls-tree -l reports BAD when the tree exists but a loose object was lost.
        if not size.isdigit():
            raise HTTPException(409, "历史版本缺少文件对象")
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
    return await _read_entries(repo, entries, {})


async def _read_entries(repo: Path, entries: dict[str, Blob], blobs: dict[Blob, bytes]) -> dict[str, bytes]:
    """Fetch each distinct object once per request, retaining every original path."""
    missing = dict.fromkeys(blob for blob in entries.values() if blob not in blobs)
    if missing:
        total = sum(size for _, size in missing)
        request = b"".join(oid + b"\n" for oid, _ in missing)
        data = await _git(repo, "cat-file", "--batch", data=request, limit=total + 128 * len(missing))
        stream = io.BytesIO(data)
        for oid, size in missing:
            if stream.readline() != oid + b" blob " + str(size).encode() + b"\n":
                raise HTTPException(409, "历史版本缺少文件对象")
            blobs[oid, size] = stream.read(size)
            if stream.read(1) != b"\n":
                raise HTTPException(409, "历史版本文件不完整")
    return {name: blobs[blob] for name, blob in entries.items()}


async def compare_commits(repo: Path, commit: str, base_commit: str | None = None) -> dict:
    """Validate limits on both complete trees but only expand objects on changed paths."""
    after = await inventory(repo, commit)
    if base_commit == commit:
        return {"files": []}
    before = await inventory(repo, base_commit) if base_commit is not None else {}
    blobs: dict[Blob, bytes] = {}
    old = await _read_entries(repo, {p: b for p, b in before.items() if after.get(p) != b}, blobs)
    new = await _read_entries(repo, {p: b for p, b in after.items() if before.get(p) != b}, blobs)
    return await asyncio.to_thread(compare, old, new)


def archive(files: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return output.getvalue()


def _patch(path: str, old: list[str], new: list[str], cap: int) -> tuple[bytes, bool]:
    output = bytearray()
    for line in difflib.unified_diff(old, new, "a/" + path, "b/" + path):
        if not line.endswith("\n"):
            line += "\n\\ No newline at end of file\n"
        data = line.encode()
        remaining = cap - len(output)
        if len(data) > remaining:
            output.extend(data[:remaining])
            return bytes(output), True
        output.extend(data)
    return bytes(output), False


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
            # Match Git line boundaries: embedded Unicode separators and CR are text.
            old, new = [io.StringIO(value.decode()).readlines() for value in (left, right)]
        except UnicodeDecodeError:
            row["binary"] = True
            continue
        # Avoid quadratic line matching on large, repetitive generated files.
        if len(old) * len(new) > 4_000_000:
            row["truncated"] = True
            continue
        patch, row["truncated"] = _patch(path, old, new, min(PATCH_LIMIT, remaining))
        # Truncation may cut off the last codepoint. Never emit a replacement glyph.
        row["patch"] = patch.decode(errors="ignore")
        remaining -= len(patch)
    return {"files": files}

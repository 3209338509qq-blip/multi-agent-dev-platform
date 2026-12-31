"""Publish exactly the current deliverables, without inheriting workspace Git history."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import io
import os
from pathlib import Path
import re
import tempfile
import zipfile

from fastapi import HTTPException

from app.agents.git import _run_git, automated_commit_args
from app.schemas import GitHubPublishRequest


async def _gh(gh: str, args: list[str], cwd: Path | None, timeout: int) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        gh, *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"},
    )
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.communicate()
        raise
    return proc.returncode, output.decode("utf-8", "replace")


async def active_account(gh: str, cwd: Path | None = None, timeout: int = 3) -> str | None:
    # gh auth status can list multiple hosts, accounts and tokens. Ask for
    # just the active login, from the same host that will receive the push.
    code, login = await _gh(gh, ["api", "--hostname", "github.com", "user", "--jq", ".login"], cwd, timeout)
    login = login.strip()
    return login if not code and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,99}", login) else None


def _unpack(data: bytes, target: Path) -> None:
    # Only receives the archive constructed by services.artifacts, never an upload.
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if not any(name.startswith("src/") for name in archive.namelist()):
            raise HTTPException(400, "项目尚未生成可推送的源码文件")
        archive.extractall(target)


async def publish_snapshot(gh: str, data: bytes, body: GitHubPublishRequest) -> str:
    with tempfile.TemporaryDirectory(prefix="madp-publish-") as tmp:
        repo = Path(tmp)
        await asyncio.to_thread(_unpack, data, repo)
        try:
            target = body.repo_name
            if body.expected_account:
                login = await active_account(gh, repo, 8)
                if not login or login.lower() != body.expected_account.lower():
                    raise HTTPException(409, "GitHub 账号已变化或暂时无法确认，请重新检查账号")
                target = f"{login}/{body.repo_name}"
            else:
                code, _ = await _gh(gh, ["auth", "status", "--hostname", "github.com"], repo, 8)
                if code:
                    raise HTTPException(503, "GitHub CLI 尚未登录，请先在终端运行 gh auth login")
            for args in (["init", "-b", "main"], ["add", "-f", "--", "."],
                         ["-c", "user.name=MADP Agent", "-c", "user.email=agent@madp.local",
                          *automated_commit_args("Initial MADP delivery")]):
                code, _, _ = await _run_git(args, repo)
                if code:
                    raise HTTPException(500, "创建交付快照失败，请检查本机 Git 配置")
            cmd = ["repo", "create", target, "--private" if body.private else "--public",
                   "--source", ".", "--remote", "origin", "--push"]
            if body.description.strip():
                cmd.append("--description=" + body.description.strip())
            code, output = await _gh(gh, cmd, repo, 45)
        except asyncio.TimeoutError:
            raise HTTPException(504, "发布超时，请检查 GitHub 是否已创建同名仓库后再重试") from None
        except OSError:
            raise HTTPException(503, "无法启动本机 Git 或 GitHub CLI") from None
        if code:
            raise HTTPException(502, "GitHub 发布失败，请检查仓库名称、访问权限和网络连接")
        return repository_url(output, body.repo_name, body.expected_account)


def repository_url(output: str, name: str, account: str | None = None) -> str:
    """Only accept the exact repository reported by gh. Never repeat a remote mutation."""
    pattern = r"(?<!\S)https://github\.com/[a-z0-9_][a-z0-9_-]*/" + re.escape(name) + r"/?(?=\s|$)"
    links = {url.rstrip("/") for url in re.findall(pattern, output, re.I | re.ASCII)}
    if len(links) != 1 or (account and next(iter(links)).split("/")[3].lower() != account.lower()):
        raise HTTPException(502, "无法确认创建结果，请先在 GitHub 核对仓库和提交记录")
    return links.pop()

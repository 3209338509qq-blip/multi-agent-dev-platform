"""Git Agent：异步执行 Git 操作（init / add / commit），避免阻塞事件循环。"""
from __future__ import annotations
import asyncio
import logging
import os
import stat
from contextlib import suppress
from pathlib import Path

from app.agents import AgentContext, AgentResult, BaseAgent
from app.models import AgentRole, TaskStatus
from app.services.workspace_files import write_text
from app.services.artifacts import allowed, source_revision
from app.services import deliveries

logger = logging.getLogger("madp.agents.git")
GIT_TIMEOUT_SECONDS = 30
DEFAULT_GITIGNORE = ".agent/\n.env\n.env.*\n*.key\n*.pem\n__pycache__/\n.pytest_cache/\n.venv/\nvenv/\nnode_modules/\n*.db*\n*.sqlite*\n*.log\n*.p12\n*.pfx\n"


def automated_commit_args(message: str) -> list[str]:
    # Scope overrides to this commit, including reused workspaces. --no-verify
    # alone would still allow prepare-commit-msg and post-commit hooks to run.
    return ["-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}",
            "commit", "--no-verify", "-m", message]


async def _run_git(args: list[str], cwd: Path, timeout: float = GIT_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        "git", *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            process.kill()
        await process.communicate()
        raise
    return (
        process.returncode or 0,
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
    )


def _check_exportable_files(repo: Path) -> None:
    # Git blobs lose link counts. Check before staging a downloadable snapshot.
    def fail(error: OSError) -> None:
        raise error

    for root, dirs, files in os.walk(repo, onerror=fail):
        dirs[:] = [name for name in dirs if allowed([name])]
        for name in files:
            if allowed([name]):
                info = (Path(root) / name).lstat()
                if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                    raise ValueError("交付文件包含硬链接，请改用独立文件后重试")


class GitAgent(BaseAgent):
    role = AgentRole.GIT

    async def run(self, ctx: AgentContext) -> AgentResult:
        result = await self._commit(ctx)
        if result.status == TaskStatus.SUCCESS and ctx.tested_revision:
            # Verify the immutable Git tree, including the no-changes path. Git filters,
            # ignore rules or a simultaneous local edit may change the staged bytes.
            output = result.output_data or {}
            commit = output.get("hash") or output.get("head")
            try:
                files = await deliveries.snapshot(Path(ctx.workspace_path), commit)
                if await asyncio.to_thread(source_revision, files) != ctx.tested_revision:
                    return AgentResult(TaskStatus.FAILED, retryable=False,
                                       error="Git 提交中的源码与测试版本不一致，请检查忽略规则或本地修改后重新运行。")
            except Exception as exc:
                return AgentResult(TaskStatus.FAILED, retryable=False, error=f"无法核对 Git 交付版本：{exc}")
        return result

    async def _commit(self, ctx: AgentContext) -> AgentResult:
        try:
            repo_path = Path(ctx.workspace_path)
            src_path = repo_path / "src"

            if any((repo_path / item).is_symlink() for item in (".git", ".gitignore", "src")):
                return AgentResult(status=TaskStatus.FAILED, error="Git 工作区不能使用符号链接")
            if not src_path.is_dir():
                return AgentResult(status=TaskStatus.FAILED, error="src/ 目录不存在")

            gitignore = repo_path / ".gitignore"
            if not gitignore.exists():
                write_text(repo_path, Path(".gitignore"), DEFAULT_GITIGNORE)

            if not (repo_path / ".git").exists():
                code, _, err = await _run_git(["init"], repo_path)
                if code != 0:
                    return AgentResult(status=TaskStatus.FAILED, error=f"Git init error: {err[:500]}")
                await _run_git(["config", "user.email", "agent@madp.local"], repo_path)
                await _run_git(["config", "user.name", "MADP Agent"], repo_path)

            await asyncio.to_thread(_check_exportable_files, repo_path)
            code, _, err = await _run_git(["add", "-A"], repo_path)
            if code != 0:
                return AgentResult(status=TaskStatus.FAILED, error=f"Git add error: {err[:500]}")

            code, status_out, err = await _run_git(["status", "--porcelain"], repo_path)
            if code:
                return AgentResult(status=TaskStatus.FAILED, error=f"Git status error: {err[:500]}")
            if not status_out.strip():
                code, head, _ = await _run_git(["rev-parse", "--verify", "HEAD"], repo_path)
                if code:
                    return AgentResult(status=TaskStatus.FAILED, error="未发现可交付的 Git 提交")
                return AgentResult(
                    status=TaskStatus.SUCCESS,
                    output_data={"message": "No changes to commit", "hash": None, "head": head.strip(), "changed_files": []},
                )

            commit_msg = (ctx.input_data or {}).get("commit_message", "feat: auto-generated by MADP agents")
            code, out, err = await _run_git(automated_commit_args(commit_msg), repo_path)
            if code != 0:
                return AgentResult(status=TaskStatus.FAILED, error=f"Git commit error: {err[:500]}")

            code, hash_out, err = await _run_git(["rev-parse", "HEAD"], repo_path)
            if code != 0:
                return AgentResult(status=TaskStatus.FAILED, error=f"Git rev-parse error: {err[:500]}")
            commit_hash = hash_out.strip()

            code, paths, _ = await _run_git(
                ["diff-tree", "--root", "--no-commit-id", "-r", "--name-only", "-z", "HEAD"], repo_path,
            )
            changed = [name for name in paths.split("\0") if allowed(name.split("/"))] if not code else None
            logger.info("Git commit: %s (%s)", commit_hash[:8], commit_msg)

            return AgentResult(
                status=TaskStatus.SUCCESS,
                output_data={"hash": commit_hash, "message": commit_msg, "changed_files": changed, "output": out[-500:]},
            )

        except asyncio.TimeoutError:
            return AgentResult(status=TaskStatus.FAILED, error="Git 操作超时")
        except Exception as e:
            logger.exception("Git Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

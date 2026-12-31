"""Test Agent：真实执行 pytest，以退出码和 JUnit 报告判断结果。"""
from __future__ import annotations

import asyncio
from hashlib import sha256
import re
import logging
import os
import signal
from contextlib import suppress
from pathlib import Path
from shutil import which
from uuid import uuid4
import sys
import tempfile
import xml.etree.ElementTree as ET

from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.process_output import pytest_excerpt, read_output
from app.agents.pytest_paths import shadows_pytest
from app.models import AgentRole, TaskStatus
from app.sandbox import DOCKER_TEST_IMAGE, build_docker_pytest_command
from app.services.artifacts import copy_sources

logger = logging.getLogger("madp.agents.test")

SMOKE_TEST = '''"""基础检查不等于业务验收；验证依赖清单和 Python 语法。"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def test_requirements_exists():
    assert (ROOT / "requirements.txt").is_file(), "requirements.txt 缺失"

def test_source_syntax():
    files = [p for p in ROOT.rglob("*.py")
             if not {"tests", ".venv", "venv", "__pycache__"}.intersection(p.relative_to(ROOT).parts)]
    assert files, "未找到 Python 源码"
    for path in files:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
'''


async def _run_command(
    args: list[str], cwd: Path, timeout: float = 120, *, env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """不阻塞事件循环；超时或取消时回收子进程。"""
    separate_process_group = os.name == "posix"
    process = await asyncio.create_subprocess_exec(
        *args, cwd=str(cwd), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        start_new_session=separate_process_group, env=env,
    )
    try:
        async with asyncio.timeout(timeout):
            output = await read_output(process.stdout)
            await process.wait()
    except (asyncio.TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            if separate_process_group:
                os.killpg(process.pid, signal.SIGKILL)
            elif process.returncode is None:
                process.kill()
        await read_output(process.stdout)
        await process.wait()
        raise
    return process.returncode, output


def _build_env() -> dict[str, str]:
    # 构建项目依赖也可能运行项目代码，不向构建进程传入平台凭据。
    allowed = {"PATH", "HOME", "USER", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "WINDIR",
               "LANG", "LC_ALL", "UV_CACHE_DIR", "UV_OFFLINE", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    return {k: v for k, v in os.environ.items() if k in allowed}


def _local_diagnostics(output: str, root: Path) -> str:
    """Map the known disposable copy to workspace paths, never arbitrary absolute paths."""
    # On macOS the process may see /private/var while pytest reports /var.
    for directory in {root, root.resolve()}:
        output = output.replace(str(directory / "src" / "backend") + os.sep, "src/backend/")
        output = output.replace(str(directory) + os.sep, "<test>/")
    return output


async def _prepare_local_sources(workspace: Path, temp: Path) -> Path:
    # Relative SQLite paths and pytest writes must not touch the user's project.
    backend = temp / "src/backend"
    backend.mkdir(parents=True)
    worker = asyncio.create_task(asyncio.to_thread(copy_sources, workspace, temp))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        # Wait for the worker before the temporary tree is removed.
        await asyncio.gather(worker, return_exceptions=True)
        raise
    return backend


class TestAgent(BaseAgent):
    role = AgentRole.TEST

    def __init__(self, python: str | None = None, *, sandbox_backend: str = "local") -> None:
        self._sandbox = sandbox_backend
        self._python = python or sys.executable

    def _local_revision(self) -> str | None:
        # Do not persist machine paths. A uv selector such as "3.12" may resolve
        # differently next time, so never reuse it without an identifiable binary.
        try:
            # Runs in the original workspace may have depended on a pre-existing database.
            digest = sha256(b"local-exported-source-v1\0")
            for executable in (self._python, "uv"):
                resolved = which(executable)
                if not resolved:
                    return None
                path = Path(resolved).resolve(strict=True)
                info = path.stat()
                digest.update(repr((executable, str(path), info.st_dev, info.st_ino,
                                    info.st_size, info.st_mtime_ns)).encode())
            return digest.hexdigest()
        except (OSError, RuntimeError):
            return None

    async def _docker_image(self) -> tuple[str, str]:
        docker = which("docker")
        if not docker:
            raise RuntimeError("未找到 Docker，请先安装并启动 Docker 或修改测试设置")
        try:
            code, output = await _run_command(
                [docker, "image", "inspect", "--format", "{{.Id}}", DOCKER_TEST_IMAGE],
                Path.cwd(), timeout=4,
            )
        except (OSError, asyncio.TimeoutError):
            raise RuntimeError("无法连接 Docker，请确认 Docker 正在运行") from None
        if code:
            raise RuntimeError("Docker 或测试镜像不可用，请启动 Docker 并执行 make sandbox-image")

        ids = [line.strip() for line in output.splitlines() if re.fullmatch(r"sha256:[0-9a-f]{64}", line.strip())]
        if len(ids) != 1:
            raise RuntimeError("无法确认 Docker 测试镜像 ID，请检查镜像后重试")
        return docker, ids[0]

    async def preflight(self) -> None:
        if self._sandbox == "docker":
            await self._docker_image()
        elif self._sandbox != "local":
            raise RuntimeError("未知的测试沙箱配置")

    async def can_reuse_result(self, previous: dict) -> bool:
        if previous.get("sandbox") != self._sandbox:
            return False
        if self._sandbox == "local":
            revision = self._local_revision()
            return bool(revision and revision == previous.get("runtime_revision"))
        if self._sandbox != "docker" or not previous.get("image_id"):
            return False
        try:
            _, image = await self._docker_image()
        except RuntimeError:
            return False  # Invalidate the old result. Preflight will report an unavailable engine.
        return image == previous["image_id"]

    async def run(self, ctx: AgentContext) -> AgentResult:
        phase = "创建测试环境"
        try:
            workspace = Path(ctx.workspace_path).resolve()
            backend_dir = workspace / "src" / "backend"
            if backend_dir.resolve() != backend_dir or (backend_dir / "tests").is_symlink():
                return self._environment_error("测试目录不允许使用符号链接")
            if not backend_dir.is_dir():
                return AgentResult(status=TaskStatus.FAILED, error="后端代码目录不存在")
            # Both runners start Python from this directory, ahead of site-packages.
            for entry in backend_dir.iterdir():
                if shadows_pytest(entry.name):
                    return self._environment_error(f"后端顶层名称 {entry.name} 与测试运行环境冲突，请先重命名")

            # Colima may share the workspace but not macOS's private TMPDIR.
            # Keep the writable report mount separate from the read-only source tree.
            report_parent = workspace if self._sandbox == "docker" else None
            with tempfile.TemporaryDirectory(prefix=".madp-pytest-", dir=report_parent) as temp_dir:
                if self._sandbox == "local":
                    # Install dependencies and run tests on the same fresh copy.
                    try:
                        backend_dir = await _prepare_local_sources(workspace, Path(temp_dir))
                    except Exception as exc:
                        return self._environment_error(f"复制测试源码失败：{exc}")

                tests_dir = backend_dir / "tests"
                old_smoke = tests_dir / "test_smoke.py"
                ignore = []
                if (not old_smoke.is_symlink() and old_smoke.is_file()
                        and old_smoke.stat().st_size == len(SMOKE_TEST.encode())
                        and old_smoke.read_bytes() == SMOKE_TEST.encode()):
                    # 之前的版本会把诊断文件留在工作区，重跑时仍不能算作业务测试。
                    ignore.append("--ignore=tests/test_smoke.py")
                smoke_only = not any(
                    file != old_smoke or not ignore
                    for pattern in ("test_*.py", "*_test.py") for file in tests_dir.rglob(pattern)
                )

                report_path = Path(temp_dir) / "report.xml"
                # Use the same cwd-relative selection as Docker. An absolute
                # target through a symlink can yield ../../.../temp/... node IDs.
                target = Path("tests")
                if smoke_only:
                    target = Path(temp_dir) / "test_smoke.py"
                    target.write_text(
                        SMOKE_TEST.replace("Path(__file__).resolve().parent.parent", "Path.cwd()"),
                        encoding="utf-8",
                    )
                if self._sandbox == "docker":
                    phase = "Docker 测试"
                    docker, image = await self._docker_image()
                    environment = {"image_id": image}
                    name = f"madp-test-{uuid4().hex}"
                    args = build_docker_pytest_command(
                        docker, backend_dir, Path(temp_dir),
                        "/out/test_smoke.py" if smoke_only else "tests", name=name, image=image,
                    )
                    args.extend(ignore)
                    try:
                        code, output = await _run_command(args, backend_dir)
                    except (asyncio.CancelledError, asyncio.TimeoutError):
                        # 只杀掉 docker 客户端不会终止守护进程中的容器。
                        with suppress(OSError, asyncio.TimeoutError):
                            await _run_command([docker, "rm", "-f", name], backend_dir, timeout=5)
                        raise
                    if code == 125 and "mount" in output.lower():
                        return self._environment_error(
                            "Docker 无法挂载源码或报告目录。请确认项目工作区已共享给当前 Docker 环境，且允许写入测试报告。",
                            output, code,
                        )
                    if code in (125, 126, 127) or not report_path.exists():
                        return self._environment_error(
                            "Docker 测试未生成报告，请检查工作区共享与写权限，并确认已执行 make sandbox-image", output, code,
                        )
                elif self._sandbox == "local":
                    environment = {"runtime_revision": self._local_revision()}
                    uv = which("uv")
                    if uv is None:
                        return self._environment_error("未找到 uv，无法创建项目测试环境")
                    venv = Path(temp_dir) / "venv"
                    code, output = await _run_command(
                        [uv, "--no-config", "venv", "--no-project", "--no-python-downloads",
                         "--python", self._python, str(venv)],
                        backend_dir, env=_build_env(),
                    )
                    if code != 0:
                        return self._environment_error("无法创建项目测试环境", _local_diagnostics(output, Path(temp_dir)), code)

                    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
                    python_cmd = str(scripts / ("python.exe" if os.name == "nt" else "python"))
                    install = [uv, "--no-config", "pip", "install", "--python", python_cmd, "pytest"]
                    req_file = backend_dir / "requirements.txt"
                    if req_file.exists():
                        install.extend(["-r", str(req_file)])
                    phase = "安装测试依赖"
                    code, output = await _run_command(
                        install, backend_dir, timeout=240, env=_build_env(),
                    )
                    if code != 0:
                        output = _local_diagnostics(output, Path(temp_dir))
                        return AgentResult(
                            status=TaskStatus.FAILED, error="依赖安装失败，测试未执行",
                            output_data={"output": output[-4000:], "exit_code": code, "phase": "install", "sandbox": self._sandbox},
                        )

                    safe_keys = {
                        "HOME", "USER", "LOGNAME", "TMPDIR", "TEMP", "TMP",
                        "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
                        "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR",
                        "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
                    }
                    env = {k: v for k, v in os.environ.items() if k in safe_keys}
                    env["PATH"] = os.pathsep.join([str(scripts), os.environ.get("PATH", "")])
                    env["VIRTUAL_ENV"] = str(venv)
                    env["PYTHONDONTWRITEBYTECODE"] = "1"
                    phase = "执行项目测试"
                    code, output = await _run_command(
                        [python_cmd, "-m", "pytest", str(target), *ignore, "-v", "--tb=short",
                         "-p", "no:cacheprovider", f"--junitxml={report_path}"], backend_dir, env=env,
                    )
                    output = _local_diagnostics(output, Path(temp_dir))
                else:
                    return self._environment_error("未知的测试沙箱配置")
                if self._sandbox == "docker":
                    output = re.sub(r"(?m)^(file )?/tmp/project/", r"\1src/backend/", output)
                result = self._report(report_path, code, output, smoke_only)
                result.output_data = {**(result.output_data or {}), **environment}
                return result
        except asyncio.TimeoutError:
            return self._environment_error(f"{phase}超时")
        except Exception as exc:
            logger.exception("Test Agent failed")
            return self._environment_error(str(exc))

    def _environment_error(self, message: str, output: str = "", code: int | None = None) -> AgentResult:
        return AgentResult(
            status=TaskStatus.FAILED, error=message, retryable=False,
            output_data={"phase": "environment", "sandbox": self._sandbox,
                         "output": output[-4000:], "exit_code": code},
        )

    def _report(self, report_path: Path, code: int, output: str, smoke_only: bool) -> AgentResult:
        counts = {"passed": 0, "failed": 0, "skipped": 0, "total": 0}
        report_valid = (
            not report_path.is_symlink() and report_path.is_file()
            and report_path.stat().st_nlink == 1 and report_path.stat().st_size <= 8 * 1024 * 1024
        )
        if report_valid:
            try:
                report = ET.parse(report_path).getroot()
                for case in report.iter("testcase"):
                    counts["total"] += 1
                    if case.find("failure") is not None or case.find("error") is not None:
                        counts["failed"] += 1
                    elif case.find("skipped") is not None:
                        counts["skipped"] += 1
                    else:
                        counts["passed"] += 1
            except ET.ParseError:
                report_valid = False

        success = not smoke_only and code == 0 and report_valid and counts["passed"] > 0 and counts["failed"] == 0
        error = f"测试未通过（退出码 {code}，通过 {counts['passed']}，失败 {counts['failed']}）"
        if smoke_only:
            error = "未找到项目测试，仅执行了基础检查"
        return AgentResult(
            status=TaskStatus.SUCCESS if success else TaskStatus.FAILED,
            error=None if success else error,
            retryable=not smoke_only and report_valid and counts["failed"] > 0,
            output_data={**counts, "sandbox": self._sandbox, "output": pytest_excerpt(output), "exit_code": code,
                         "smoke_only": smoke_only, "report_valid": report_valid},
        )

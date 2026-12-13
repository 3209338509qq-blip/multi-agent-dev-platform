"""Test Agent：真实执行 pytest，以退出码和 JUnit 报告判断结果。"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
from contextlib import suppress
from pathlib import Path
from shutil import which
import sys
import tempfile
import xml.etree.ElementTree as ET

from app.agents import AgentContext, AgentResult, BaseAgent
from app.models import AgentRole, TaskStatus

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
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            if separate_process_group:
                os.killpg(process.pid, signal.SIGKILL)
            elif process.returncode is None:
                process.kill()
        await process.communicate()
        raise
    return process.returncode, stdout.decode("utf-8", errors="replace")


class TestAgent(BaseAgent):
    role = AgentRole.TEST

    def __init__(self, python: str | None = None) -> None:
        self._python = python or sys.executable

    async def run(self, ctx: AgentContext) -> AgentResult:
        phase = "创建测试环境"
        try:
            backend_dir = (Path(ctx.workspace_path) / "src" / "backend").resolve()
            if not backend_dir.is_dir():
                return AgentResult(status=TaskStatus.FAILED, error="后端代码目录不存在")

            tests_dir = backend_dir / "tests"
            old_smoke = tests_dir / "test_smoke.py"
            ignore = []
            if old_smoke.is_file() and old_smoke.read_bytes() == SMOKE_TEST.encode("utf-8"):
                # 之前的版本会把诊断文件留在工作区，重跑时仍不能算作业务测试。
                ignore.append(f"--ignore={old_smoke}")
            smoke_only = not any(
                file != old_smoke or not ignore
                for pattern in ("test_*.py", "*_test.py") for file in tests_dir.rglob(pattern)
            )

            uv = which("uv")
            if uv is None:
                return AgentResult(status=TaskStatus.FAILED, error="未找到 uv，无法创建项目测试环境")

            with tempfile.TemporaryDirectory(prefix="madp-pytest-") as temp_dir:
                venv = Path(temp_dir) / "venv"
                code, output = await _run_command(
                    [uv, "--no-config", "venv", "--no-project", "--no-python-downloads",
                     "--python", self._python, str(venv)],
                    backend_dir,
                )
                if code != 0:
                    return AgentResult(
                        status=TaskStatus.FAILED, error="无法创建项目测试环境",
                        output_data={"output": output[-4000:], "exit_code": code, "phase": "environment"},
                    )

                scripts = venv / ("Scripts" if os.name == "nt" else "bin")
                python_cmd = str(scripts / ("python.exe" if os.name == "nt" else "python"))
                install = [uv, "--no-config", "pip", "install", "--python", python_cmd, "pytest"]
                req_file = backend_dir / "requirements.txt"
                if req_file.exists():
                    install.extend(["-r", str(req_file)])
                phase = "安装测试依赖"
                code, output = await _run_command(
                    install, backend_dir, timeout=240,
                )
                if code != 0:
                    return AgentResult(
                        status=TaskStatus.FAILED, error="依赖安装失败，测试未执行",
                        output_data={"output": output[-4000:], "exit_code": code, "phase": "install"},
                    )

                report_path = Path(temp_dir) / "report.xml"
                target = tests_dir
                if smoke_only:
                    target = Path(temp_dir) / "test_smoke.py"
                    target.write_text(
                        SMOKE_TEST.replace("Path(__file__).resolve().parent.parent", "Path.cwd()"),
                        encoding="utf-8",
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
                     f"--junitxml={report_path}"], backend_dir, env=env,
                )
                counts = {"passed": 0, "failed": 0, "skipped": 0, "total": 0}
                report_valid = report_path.is_file()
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
                output_data={**counts, "output": output[-4000:], "exit_code": code,
                             "smoke_only": smoke_only, "report_valid": report_valid},
            )
        except asyncio.TimeoutError:
            return AgentResult(status=TaskStatus.FAILED, error=f"{phase}超时")
        except Exception as exc:
            logger.exception("Test Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(exc))

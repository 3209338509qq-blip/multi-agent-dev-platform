"""沙箱执行支持：检测 Docker 守护进程并提供容器内隔离执行 pytest 能力。"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path
from shutil import which

DOCKER_TEST_IMAGE = "python:3.12-slim"


async def is_docker_available() -> bool:
    docker = which("docker")
    if not docker:
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            docker, "info", "--format", "{{.ServerVersion}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            await asyncio.wait_for(proc.communicate(), timeout=2.5)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()
            return False
        return proc.returncode == 0
    except OSError:
        return False


def build_docker_pytest_command(
    docker_bin: str,
    backend_dir: Path,
    report_dir: Path,
    target_in_container: str,
    *,
    image: str = DOCKER_TEST_IMAGE,
) -> list[str]:
    """构建无外网、限内存/CPU、只读挂载源码的 Docker pytest 命令。"""
    return [
        docker_bin, "run", "--rm",
        "--network", "none",
        "--memory", "512m",
        "--cpus", "1.0",
        "--pids-limit", "128",
        "-v", f"{backend_dir.resolve()}:/work:ro",
        "-v", f"{report_dir.resolve()}:/out:rw",
        "-w", "/work",
        image,
        "python", "-m", "pytest", target_in_container, "-v", "--tb=short",
        "--junitxml=/out/report.xml",
    ]

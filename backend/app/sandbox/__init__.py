"""沙箱执行支持：检测 Docker 守护进程并提供容器内隔离执行 pytest 能力。"""
from __future__ import annotations

import asyncio
import csv
import io
import os
from contextlib import suppress
from pathlib import Path
from shutil import which

DOCKER_TEST_IMAGE = "madp-test:local"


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


def _bind_mount(source: Path, target: str, *, readonly: bool = False) -> str:
    # Docker parses --mount as CSV. Unlike -v, an unavailable host path
    # must fail rather than silently creating an empty directory in the VM.
    output = io.StringIO()
    fields = ["type=bind", f"source={source.resolve()}", f"target={target}"]
    if readonly:
        fields.append("readonly")
    csv.writer(output).writerow(fields)
    return output.getvalue().removesuffix("\r\n")


def build_docker_pytest_command(
    docker_bin: str,
    backend_dir: Path,
    report_dir: Path,
    target_in_container: str,
    *,
    image: str = DOCKER_TEST_IMAGE,
    name: str | None = None,
) -> list[str]:
    """构建无外网、限内存/CPU、只读挂载源码的 Docker pytest 命令。"""
    return [
        docker_bin, "run", "--rm", "--pull=never",
        *(["--name", name] if name else []),
        "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m",
        "--user", f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "65534:65534",
        "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
        "--network", "none",
        "--memory", "512m",
        "--cpus", "1.0",
        "--pids-limit", "128",
        "--mount", _bind_mount(backend_dir, "/work", readonly=True),
        "--mount", _bind_mount(report_dir, "/out"),
        "-w", "/tmp",
        image,
        # SQLite 和测试夹具可写入临时副本，原始挂载始终只读。
        "sh", "-ec", 'cp -R /work /tmp/project && cd /tmp/project && exec python -m pytest "$@"',
        "pytest", target_in_container, "-v", "--tb=short", "-p", "no:cacheprovider",
        "--junitxml=/out/report.xml",
    ]

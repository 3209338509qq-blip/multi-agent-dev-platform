"""本地生成应用一键试跑服务（支持前端静态站与 FastAPI 后端隔离试跑）。"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import socket
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from shutil import which

logger = logging.getLogger("madp.preview")

SAFE_ENV_KEYS = {
    "HOME", "USER", "LOGNAME", "TMPDIR", "TEMP", "TMP",
    "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
    "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in SAFE_ENV_KEYS}
    env["PATH"] = os.environ.get("PATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def _detect_asgi_target(backend_dir: Path) -> str | None:
    if (backend_dir / "app" / "main.py").is_file():
        return "app.main:app"
    if (backend_dir / "main.py").is_file():
        return "main:app"
    if (backend_dir / "app.py").is_file():
        return "app:app"
    return None


async def _wait_for_port(port: int, proc: asyncio.subprocess.Process, timeout: float = 15.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if proc.returncode is not None:
            return False
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout=0.4)
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()
            return True
        except OSError:
            await asyncio.sleep(0.15)
    return False


@dataclass
class PreviewProcess:
    project_id: str
    mode: str
    port: int
    url: str
    process: asyncio.subprocess.Process
    temp_dir: Path | None = None

    def is_alive(self) -> bool:
        return self.process.returncode is None

    def to_dict(self) -> dict[str, object]:
        return {
            "running": self.is_alive(),
            "mode": self.mode,
            "port": self.port,
            "url": self.url,
        }


class PreviewRunner:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._active: dict[str, PreviewProcess] = {}

    def status(self, project_id: str, workspace: Path) -> dict[str, object]:
        frontend_dir = workspace / "src" / "frontend"
        backend_dir = workspace / "src" / "backend"
        available_modes: list[str] = []
        if (frontend_dir / "index.html").is_file():
            available_modes.append("frontend")
        if backend_dir.is_dir() and _detect_asgi_target(backend_dir):
            available_modes.append("backend")

        entry = self._active.get(project_id)
        if entry and entry.is_alive():
            return {**entry.to_dict(), "available_modes": available_modes}
        return {
            "running": False,
            "mode": None,
            "port": None,
            "url": None,
            "available_modes": available_modes,
        }

    async def start(self, project_id: str, workspace: Path, mode: str = "auto", python: str | None = None) -> dict[str, object]:
        async with self._lock:
            await self._stop_unlocked(project_id)

            frontend_dir = workspace / "src" / "frontend"
            backend_dir = workspace / "src" / "backend"
            has_frontend = (frontend_dir / "index.html").is_file()
            asgi_target = _detect_asgi_target(backend_dir) if backend_dir.is_dir() else None

            chosen = mode
            if chosen == "auto":
                chosen = "frontend" if has_frontend else ("backend" if asgi_target else "")
            if chosen == "frontend":
                if not has_frontend:
                    raise ValueError("未找到可试跑的前端入口文件 src/frontend/index.html")
                entry = await self._start_frontend(project_id, frontend_dir)
            elif chosen == "backend":
                if not asgi_target:
                    raise ValueError("未找到可试跑的后端 ASGI 入口（app/main.py、main.py 或 app.py）")
                entry = await self._start_backend(project_id, backend_dir, asgi_target, python=python)
            else:
                raise ValueError("当前项目尚未生成可试跑的前端或后端入口文件")

            self._active[project_id] = entry
            return {**entry.to_dict(), "available_modes": [m for m, ok in (("frontend", has_frontend), ("backend", bool(asgi_target))) if ok]}

    async def _start_frontend(self, project_id: str, frontend_dir: Path) -> PreviewProcess:
        port = _find_free_port()
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
            cwd=str(frontend_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=(os.name == "posix"),
            env=_sanitized_env(),
        )
        if not await _wait_for_port(port, proc, timeout=8.0):
            await self._kill_process(proc)
            raise RuntimeError("前端试跑服务启动失败")
        return PreviewProcess(
            project_id=project_id,
            mode="frontend",
            port=port,
            url=f"http://127.0.0.1:{port}",
            process=proc,
        )

    async def _start_backend(
        self, project_id: str, backend_dir: Path, target: str, *, python: str | None = None,
    ) -> PreviewProcess:
        uv = which("uv")
        if not uv:
            raise RuntimeError("未找到 uv，无法为生成后端创建隔离试跑环境")
        temp_dir = Path(tempfile.mkdtemp(prefix="madp-preview-"))
        try:
            venv = temp_dir / "venv"
            venv_proc = await asyncio.create_subprocess_exec(
                uv, "--no-config", "venv", "--no-project", "--no-python-downloads",
                "--python", python or sys.executable, str(venv),
                cwd=str(backend_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await asyncio.wait_for(venv_proc.communicate(), timeout=60.0)
            if venv_proc.returncode != 0:
                raise RuntimeError(f"创建试跑环境失败：{out.decode('utf-8', errors='replace')[-300:]}")

            scripts = venv / ("Scripts" if os.name == "nt" else "bin")
            py_cmd = str(scripts / ("python.exe" if os.name == "nt" else "python"))
            install_cmd = [uv, "--no-config", "pip", "install", "--python", py_cmd, "uvicorn"]
            req_file = backend_dir / "requirements.txt"
            if req_file.is_file():
                install_cmd.extend(["-r", str(req_file)])
            inst_proc = await asyncio.create_subprocess_exec(
                *install_cmd,
                cwd=str(backend_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await asyncio.wait_for(inst_proc.communicate(), timeout=180.0)
            if inst_proc.returncode != 0:
                raise RuntimeError(f"安装后端依赖失败：{out.decode('utf-8', errors='replace')[-300:]}")

            port = _find_free_port()
            env = _sanitized_env({
                "PATH": os.pathsep.join([str(scripts), os.environ.get("PATH", "")]),
                "VIRTUAL_ENV": str(venv),
            })
            proc = await asyncio.create_subprocess_exec(
                py_cmd, "-m", "uvicorn", target, "--host", "127.0.0.1", "--port", str(port),
                cwd=str(backend_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=(os.name == "posix"),
                env=env,
            )
            if not await _wait_for_port(port, proc, timeout=15.0):
                await self._kill_process(proc)
                raise RuntimeError("生成的后端服务未能在超时内监听端口")
            return PreviewProcess(
                project_id=project_id,
                mode="backend",
                port=port,
                url=f"http://127.0.0.1:{port}/docs",
                process=proc,
                temp_dir=temp_dir,
            )
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

    async def stop(self, project_id: str) -> dict[str, object]:
        async with self._lock:
            await self._stop_unlocked(project_id)
            return {"running": False, "mode": None, "port": None, "url": None}

    async def stop_all(self) -> None:
        async with self._lock:
            for project_id in list(self._active):
                await self._stop_unlocked(project_id)

    async def _stop_unlocked(self, project_id: str) -> None:
        entry = self._active.pop(project_id, None)
        if not entry:
            return
        await self._kill_process(entry.process)
        if entry.temp_dir:
            shutil.rmtree(entry.temp_dir, ignore_errors=True)

    @staticmethod
    async def _kill_process(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError):
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                await proc.wait()


preview_runner = PreviewRunner()

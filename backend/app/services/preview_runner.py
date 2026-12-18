"""本地应用试跑。前端、ASGI 后端及同源全栈模式均只监听回环地址。"""
from __future__ import annotations

import asyncio
import os
import shutil
import signal
import socket
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakValueDictionary

SAFE_ENV_KEYS = {
    "HOME", "USER", "LOGNAME", "TMPDIR", "TEMP", "TMP",
    "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
    "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "PATH",
}


def _sanitized_env(venv: Path | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in SAFE_ENV_KEYS}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if venv:
        scripts = venv / ("Scripts" if os.name == "nt" else "bin")
        env["PATH"] = os.pathsep.join([str(scripts), os.environ.get("PATH", "")])
        env["VIRTUAL_ENV"] = str(venv)
    return env


def _detect_entries(workspace: Path) -> tuple[list[str], str | None]:
    src = workspace / "src"
    frontend = src / "frontend"
    backend = src / "backend"
    modes = []
    target = None
    if workspace.is_symlink() or src.is_symlink():
        return [], None
    index = frontend / "index.html"
    if not frontend.is_symlink() and not index.is_symlink() and index.is_file():
        modes.append("frontend")
    if not backend.is_symlink() and not (backend / "app").is_symlink():
        for filename, module in (("app/main.py", "app.main"), ("main.py", "main"), ("app.py", "app")):
            path = backend / filename
            if not path.is_symlink() and path.is_file():
                target = f"{module}:app"
                modes.append("backend")
                break
    if len(modes) == 2:
        modes.append("fullstack")
    return modes, target


def _serve(mode: str, target: str, ready: Path) -> None:
    """在子进程内执行。纯前端模式下不把生成项目加入 Python 模块搜索路径。"""
    import uvicorn
    from uvicorn.importer import import_from_string

    if mode != "backend":
        from starlette.applications import Starlette
        from starlette.routing import Mount
        from starlette.staticfiles import StaticFiles

        root = (Path.cwd() if mode == "frontend" else Path.cwd().parent / "frontend").resolve()

        class PublicFiles(StaticFiles):
            def lookup_path(self, path: str):
                parts = Path(path).parts
                if any(p.startswith(".") or p.lower().endswith((".key", ".pem", ".pyc")) for p in parts):
                    return "", None
                file, info = super().lookup_path(path)
                if info and Path(file) != root / path:  # 拒绝指向隐藏文件的链接
                    return "", None
                return file, info

        static = Starlette(routes=[Mount("/", app=PublicFiles(directory=root, html=True))])

    if mode != "frontend":
        sys.path.insert(0, os.getcwd())
        backend = import_from_string(target)

    if mode == "fullstack":
        async def app(scope, receive, send):
            # 透传生命周期和 WebSocket。API 沿用生成前端约定的 /api 前缀。
            first = scope.get("path", "").lstrip("/").partition("/")[0]
            if scope["type"] != "http" or first in {"api", "docs", "redoc", "openapi.json"}:
                await backend(scope, receive, send)
            else:
                await static(scope, receive, send)
    else:
        app = static if mode == "frontend" else backend

    # 子进程直接绑定动态端口，直到 ASGI 启动完成才报告地址，避免先探测再抢占的竞态。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))

        class PreviewServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    pending = ready.with_suffix(".tmp")
                    pending.write_text(str(sock.getsockname()[1]), encoding="ascii")
                    pending.replace(ready)

        PreviewServer(uvicorn.Config(app, access_log=False)).run(sockets=[sock])


async def _kill_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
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


async def _spawn(cmd: list[str], cwd: Path, venv: Path | None = None) -> asyncio.subprocess.Process:
    # 服务可长期运行，不留下无人读取、写满后会阻塞请求的日志管道。
    return await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, env=_sanitized_env(venv), start_new_session=(os.name == "posix"),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )


async def _setup_step(cmd: list[str], cwd: Path, phase: str, timeout: float) -> None:
    proc = await _spawn(cmd, cwd)
    try:
        code = await asyncio.wait_for(proc.wait(), timeout)
        if code:
            raise RuntimeError(f"{phase}失败（退出码 {code}），请检查 Python 版本、依赖清单和包索引")
    except asyncio.TimeoutError as exc:
        raise RuntimeError(f"{phase}超时") from exc
    finally:
        await _kill_process(proc)


async def _prepare_backend(backend: Path, venv: Path, python: str | None, fullstack: bool) -> str:
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("未找到 uv，无法为生成后端创建隔离试跑环境")
    req_file = backend / "requirements.txt"
    if req_file.is_symlink():
        raise ValueError("试跑依赖清单不能是符号链接")
    base = [uv, "--no-config"]
    if os.environ.get("UV_OFFLINE", "").lower() in {"yes", "true", "1"}:
        base.append("--offline")
    await _setup_step(
        [*base, "venv", "--no-project", "--no-python-downloads",
         "--python", python or sys.executable, str(venv)], backend, "创建试跑环境", 60,
    )
    executable = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
    cmd = [*base, "pip", "install", "--python", executable, "uvicorn"]
    if fullstack:
        cmd.append("starlette")
    if req_file.is_file():
        cmd.extend(["-r", str(req_file)])
    await _setup_step(cmd, backend, "安装后端依赖", 180)
    return executable


@dataclass
class PreviewProcess:
    mode: str
    port: int
    process: asyncio.subprocess.Process
    cleanup: asyncio.Task[None]


class PreviewRunner:
    def __init__(self) -> None:
        # 不同项目可以并行试跑，一个项目安装依赖时不阻塞其它项目的停止操作。
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._active: dict[str, PreviewProcess] = {}
        self._starting: dict[str, asyncio.Task] = {}

    def status(self, project_id: str, workspace: Path) -> dict[str, object]:
        modes, _ = _detect_entries(workspace)
        entry = self._active.get(project_id)
        if entry and entry.process.returncode is None:
            suffix = "/docs" if entry.mode == "backend" else ""
            return {
                "running": True, "available_modes": modes, "mode": entry.mode,
                "port": entry.port, "url": f"http://127.0.0.1:{entry.port}{suffix}",
            }
        return {"running": False, "mode": None, "port": None, "url": None, "available_modes": modes}

    async def start(self, project_id: str, workspace: Path, mode: str = "auto", python: str | None = None) -> dict[str, object]:
        async with self._locks.setdefault(project_id, asyncio.Lock()):
            modes, target = _detect_entries(workspace)
            if not modes:
                raise ValueError("当前项目尚未生成可试跑的前端或后端入口文件")
            # auto 优先纯静态前端。显式选择全栈模式才额外安装并执行生成的后端。
            chosen = modes[0] if mode == "auto" else mode
            if chosen not in modes:
                raise ValueError("缺少所选试跑模式的入口，请检查 src/frontend/index.html 和 src/backend 下的 ASGI 入口")
            await self._stop_unlocked(project_id)
            task = asyncio.create_task(self._launch(project_id, workspace, chosen, target, python))
            self._starting[project_id] = task
            try:
                await task
            except asyncio.CancelledError:
                # 另一请求停止试跑时，正常返回已停止状态。调用方自己取消则向上传播。
                if asyncio.current_task().cancelling():
                    raise
            finally:
                self._starting.pop(project_id, None)
            return self.status(project_id, workspace)

    async def _launch(self, project_id: str, workspace: Path, mode: str, target: str | None, python: str | None) -> None:
        temp_dir = Path(tempfile.mkdtemp(prefix="madp-preview-"))
        proc = None
        try:
            src = workspace / "src"
            venv = None
            if mode == "frontend":
                cwd = src / "frontend"
                executable = sys.executable
            else:
                cwd = src / "backend"
                venv = temp_dir / "venv"
                executable = await _prepare_backend(cwd, venv, python, mode == "fullstack")
            ready = temp_dir / "port"
            cmd = [executable, "-I", "-B", str(Path(__file__).resolve()), mode, target or "", str(ready)]
            proc = await _spawn(cmd, cwd, venv)
            deadline = asyncio.get_running_loop().time() + 15.0
            while not ready.is_file():
                if proc.returncode is not None:
                    raise RuntimeError(f"试跑服务启动失败（退出码 {proc.returncode}），请检查入口、依赖和启动逻辑")
                if asyncio.get_running_loop().time() >= deadline:
                    raise RuntimeError("试跑服务启动超时")
                await asyncio.sleep(0.05)
            port = int(ready.read_text(encoding="ascii"))
            cleanup = asyncio.create_task(self._reap(project_id, proc, temp_dir))
            self._active[project_id] = PreviewProcess(mode, port, proc, cleanup)
        except BaseException:
            if proc is not None:
                await _kill_process(proc)
            await asyncio.to_thread(shutil.rmtree, temp_dir, ignore_errors=True)
            raise

    async def _reap(self, project_id: str, proc: asyncio.subprocess.Process, temp_dir: Path) -> None:
        await proc.wait()
        await asyncio.to_thread(shutil.rmtree, temp_dir, ignore_errors=True)
        entry = self._active.get(project_id)
        if entry and entry.process is proc:
            self._active.pop(project_id)

    async def stop(self, project_id: str) -> dict[str, object]:
        starting = self._starting.get(project_id)
        if starting:
            starting.cancel()
        async with self._locks.setdefault(project_id, asyncio.Lock()):
            await self._stop_unlocked(project_id)
            return {"running": False, "mode": None, "port": None, "url": None}

    async def stop_all(self) -> None:
        await asyncio.gather(*(self.stop(pid) for pid in self._active.keys() | self._starting.keys()))

    async def _stop_unlocked(self, project_id: str) -> None:
        entry = self._active.get(project_id)
        if entry:
            await _kill_process(entry.process)
            await asyncio.shield(entry.cleanup)


if __name__ == "__main__":
    _serve(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
else:
    preview_runner = PreviewRunner()

"""本机试跑的回归测试。用已安装的 Python 依赖运行生成服务，无需包索引。"""
import asyncio
import sys
from pathlib import Path

import httpx
import pytest

from app.services import preview_runner as preview


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    frontend = tmp_path / "src/frontend"
    frontend.mkdir(parents=True)
    (frontend / "index.html").write_text("<h1>preview</h1>")
    (frontend / "main.js").write_text("fetch('/api/echo')")
    backend = tmp_path / "src/backend"
    backend.mkdir()
    (backend / "app.py").write_text("""
import os
from fastapi import FastAPI

app = FastAPI()

@app.post("/api/echo")
async def echo(data: dict, q: str):
    print("log" * 100000, flush=True)
    return {"data": data, "q": q, "key": os.environ.get("LLM_API_KEY")}
""")
    return tmp_path


@pytest.fixture
async def runner(monkeypatch, workspace):
    async def local_python(*args):
        return sys.executable

    monkeypatch.setattr(preview, "_prepare_backend", local_python)
    monkeypatch.setenv("LLM_API_KEY", "private-test-value")
    instance = preview.PreviewRunner()
    try:
        yield instance
    finally:
        await instance.stop_all()


async def test_fullstack_same_origin_and_cleanup(workspace, runner):
    assert runner.status("p", workspace)["available_modes"] == ["frontend", "backend", "fullstack"]
    info = await runner.start("p", workspace, mode="fullstack")
    assert info["mode"] == "fullstack"
    async with httpx.AsyncClient(base_url=info["url"], trust_env=False) as client:
        assert (await client.get("/")).text == "<h1>preview</h1>"
        assert (await client.get("/main.js")).text == "fetch('/api/echo')"
        assert (await client.get("/docs")).status_code == 200
        assert "/api/echo" in (await client.get("/openapi.json")).json()["paths"]
        response = await client.post("/api/echo?q=ok", json={"n": 1})
        assert response.json() == {"data": {"n": 1}, "q": "ok", "key": None}
    await runner.stop("p")
    assert not runner.status("p", workspace)["running"]
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", info["port"])


async def test_auto_only_serves_static_files_and_invalid_mode_preserves_service(workspace, runner):
    frontend = workspace / "src/frontend"
    (frontend / ".env").write_text("private")
    (frontend / "linked.txt").symlink_to(workspace / "src/backend/app.py")
    (frontend / "alias.txt").symlink_to(frontend / ".env")
    (frontend / "uvicorn.py").write_text("raise RuntimeError('must not be imported')")
    info = await runner.start("p", workspace)
    assert info["mode"] == "frontend"
    with pytest.raises(ValueError):
        await runner.start("p", workspace, mode="invalid")
    async with httpx.AsyncClient(base_url=info["url"], trust_env=False) as client:
        assert (await client.get("/")).status_code == 200
        for name in (".env", "linked.txt", "alias.txt", "api/echo", "docs"):
            assert (await client.get("/" + name)).status_code == 404


async def test_parallel_projects_and_unexpected_process_exit(workspace, runner):
    first, second = await asyncio.gather(
        runner.start("first", workspace), runner.start("second", workspace, mode="backend"),
    )
    assert first["port"] != second["port"]
    assert second["url"].endswith("/docs")
    async with httpx.AsyncClient(trust_env=False) as client:
        assert (await client.get(second["url"])).status_code == 200
    entry = runner._active["second"]
    entry.process.kill()
    await asyncio.wait_for(entry.cleanup, timeout=5)
    assert "second" not in runner._active
    assert runner.status("first", workspace)["running"]


async def test_setup_timeout_kills_process_and_sanitizes_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "private-test-value")
    assert "LLM_API_KEY" not in preview._sanitized_env()
    proc = await preview._spawn([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path)

    async def started(*args):
        return proc

    monkeypatch.setattr(preview, "_spawn", started)
    with pytest.raises(RuntimeError, match="安装依赖超时"):
        await preview._setup_step([], tmp_path, "安装依赖", timeout=0.05)
    assert proc.returncode is not None


async def test_stop_cancels_install_and_removes_temp_dir(workspace, runner, monkeypatch):
    started = asyncio.Event()
    temp_dirs = []

    async def hold_install(backend, venv, *args):
        temp_dirs.append(venv.parent)
        started.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(preview, "_prepare_backend", hold_install)
    task = asyncio.create_task(runner.start("p", workspace, mode="backend"))
    await asyncio.wait_for(started.wait(), timeout=2)
    await asyncio.wait_for(runner.stop("p"), timeout=2)
    assert not (await task)["running"]
    assert not temp_dirs[0].exists()
    assert not runner.status("p", workspace)["running"]


async def test_failed_start_removes_temp_dir(workspace, runner, monkeypatch):
    temp_dirs = []

    async def broken(backend, venv, *args):
        temp_dirs.append(venv.parent)
        raise RuntimeError("failed")

    monkeypatch.setattr(preview, "_prepare_backend", broken)
    with pytest.raises(RuntimeError, match="failed"):
        await runner.start("p", workspace, "backend")
    assert not temp_dirs[0].exists()
    assert not runner.status("p", workspace)["running"]


async def test_symlink_entry_points_do_not_enable_preview(workspace, runner):
    src = workspace / "src"
    (src / "frontend/index.html").unlink()
    (src / "frontend/index.html").symlink_to(src / "frontend/main.js")
    (src / "backend").rename(src / "other")
    (src / "backend").symlink_to(src / "other", target_is_directory=True)
    assert runner.status("p", workspace)["available_modes"] == []
    with pytest.raises(ValueError):
        await runner.start("p", workspace)


async def test_broken_asgi_never_reports_a_ready_port(workspace, runner):
    (workspace / "src/backend/app.py").write_text("raise ValueError('broken app')")
    with pytest.raises(RuntimeError, match="试跑服务启动失败"):
        await runner.start("p", workspace, mode="fullstack")
    assert not runner.status("p", workspace)["running"]
    assert not runner._active and not runner._starting


async def test_caller_cancellation_propagates_and_reaps_child(workspace, runner, monkeypatch):
    started = asyncio.Event()
    processes = []
    spawn = preview._spawn

    async def hold_startup(cmd, cwd, venv):
        child = await spawn([sys.executable, "-c", "import time; time.sleep(60)"], cwd)
        processes.append(child)
        started.set()
        return child

    monkeypatch.setattr(preview, "_spawn", hold_startup)
    task = asyncio.create_task(runner.start("p", workspace, mode="frontend"))
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert processes[0].returncode is not None
    assert not runner._active and not runner._starting

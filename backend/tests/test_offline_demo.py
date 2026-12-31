"""Exercise the demo's own lifespan even when CI has not built Vite yet."""
import os
from pathlib import Path
import shutil
import subprocess
import sys


def test_first_offline_launch_isolated_and_restart_safe(tmp_path):
    root = Path(__file__).resolve().parents[2]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(root / "scripts/offline_demo.py", scripts / "offline_demo.py")
    dist = tmp_path / "frontend/dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><head></head></html>", encoding="utf-8")
    (tmp_path / ".env").write_text("LLM_MAX_TOKENS=invalid-regular-config\n", encoding="utf-8")
    # The demo installs a process-wide agent registry and adds its own routes.
    # Keep both changes in a child, as in the real launcher.
    env = {key: os.environ[key] for key in ("PATH", "LANG", "TMPDIR", "SYSTEMROOT") if key in os.environ}
    env.update(
        PYTHONPATH=os.pathsep.join([str(root / "backend"), str(scripts), str(root / "backend/tests")]),
        MADP_OFFLINE_DEMO="1", MADP_WORDS_PYTHON=sys.executable, MADP_DEMO_WORDS_PORT="54321",
        DATABASE_URL=f"sqlite+aiosqlite:///{tmp_path}/data/demo.db", WORKSPACE_ROOT=str(tmp_path / "workspace"),
        LLM_API_KEY="fixture-only", REDIS_URL="redis://127.0.0.1:1",
    )
    subprocess.run([sys.executable, "-c", "from test_offline_demo import probe_offline_demo; probe_offline_demo()"],
                   cwd=tmp_path, env=env, timeout=30, check=True)


def probe_offline_demo():
    from fastapi.testclient import TestClient
    from app import config

    config.ENV_FILE = Path(".env")
    from offline_demo import EXAMPLE, _seed_component, app

    assert EXAMPLE.parent.parent == Path.cwd()
    assert not config.get_settings().llm_api_key
    first = None
    for _ in range(2):
        with TestClient(app) as client:
            assert 'name="madp-demo-words-port" content="54321"' in client.get("/").text
            assert client.get("/api/system/config").status_code == 403
            assert client.get("/health/ready").json()["checks"] == {"database": "ok", "redis": "disabled"}
            project, = client.get("/api/projects").json()
            assert first is None or project["id"] == first
            first = project["id"]
            endpoint = "/api/projects/" + first
            assert len(client.get(endpoint + "/tasks").json()) == 1
            assert len(client.get(endpoint + "/events").json()) == 1
    folder = EXAMPLE / "backend"
    folder.mkdir(parents=True)
    for file in ("main.py", ".env", "dailywords.db", "personal.key"):
        (folder / file).write_text("test", encoding="utf-8")
    workspace = Path(project["workspace_path"])
    _seed_component(workspace, "backend")
    output = workspace / "src/backend"
    assert [p.name for p in output.iterdir()] == ["main.py"]
    (output / "main.py").write_text("manual edit", encoding="utf-8")
    _seed_component(workspace, "backend")
    assert (output / "main.py").read_text(encoding="utf-8") == "manual edit"

"""Real Git objects under temporary workspaces, no external repositories."""
import io
import zipfile

import pytest
from httpx import AsyncClient, ASGITransport

from app import database
from app.agents import AgentContext
from app.agents.git import GitAgent
from app.config import get_settings
from app.main import app
from app.models import AgentRole, Event, Project, ProjectStatus, TaskStatus
from app.services import deliveries, artifacts, publish


@pytest.fixture
async def history(tmp_path, monkeypatch):
    engine = database.create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/db.sqlite")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "async_session_factory", database.async_sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(get_settings(), "workspace_root", str(tmp_path))
    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        project = (await client.post("/api/projects", json={"name": "history", "requirement": "test"})).json()
        pid = project["id"]
        ws = tmp_path / "projects" / pid
        src = ws / "src"
        src.mkdir()
        (src / "页面.html").write_text("old\n")
        (src / "remove.py").write_text("old")
        (src / "binary.bin").write_bytes(b"\x00\xff")
        (src / ".private").write_text("secret")
        (src / "alias").symlink_to(src / ".private")
        ctx = AgentContext("git", pid, AgentRole.GIT, "commit", "", workspace_path=ws)
        seqs = []
        for i in range(2):
            if i:
                (src / "页面.html").write_text("new\n")
                (src / "remove.py").unlink()
                (src / "added.txt").write_text("new")
                (src / "binary.bin").write_bytes(b"\x00\x01")
            result = await GitAgent().run(ctx)
            assert result.status == TaskStatus.SUCCESS, result.error
            async with database.async_session_factory() as db:
                (await db.get(Project, pid)).status = ProjectStatus.COMPLETED
                event = Event(project_id=pid, type="project_completed",
                              payload={"delivery": {"commit": result.output_data["hash"]}})
                db.add(event)
                await db.commit()
                seqs.append(event.id)
        (src / "页面.html").write_text("unverified")
        (src / "extra.py").write_text("unverified")
        yield client, f"/api/projects/{pid}", ws, seqs
    await engine.dispose()


async def test_snapshot_excludes_later_changes_private_files_and_links(history):
    client, path, ws, (first, last) = history
    resp = await client.get(f"{path}/deliveries/{first}/download")
    assert resp.status_code == 200, resp.content
    assert resp.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        assert sorted(z.namelist()) == ["src/binary.bin", "src/remove.py", "src/页面.html"]
        assert z.read("src/页面.html") == b"old\n"
    assert (ws / "src/页面.html").read_text() == "unverified"
    response = await client.get(f"{path}/deliveries/{last}/diff?base_seq={first}")
    rows = {row["path"]: row for row in response.json()["files"]}
    assert rows["src/binary.bin"]["binary"] and rows["src/binary.bin"]["patch"] is None
    assert rows["src/remove.py"]["status"] == "deleted"
    assert rows["src/added.txt"]["status"] == "added"
    assert "-old\n+new\n" in rows["src/页面.html"]["patch"]
    assert len(rows) == 4
    assert (await client.get(f"{path}/deliveries/{last}/diff?base_seq={last}")).status_code == 422
    assert (await client.get(f"{path}/deliveries/{2**63}/download")).status_code == 422


async def test_git_blocks_exportable_hardlinks_before_commit(history):
    _, _, ws, _ = history
    (ws / "src" / "copy.txt").hardlink_to(ws / "src" / ".private")
    ctx = AgentContext("git", ws.name, AgentRole.GIT, "commit", "", workspace_path=ws)
    result = await GitAgent().run(ctx)
    assert result.status == TaskStatus.FAILED
    assert "硬链接" in result.error


async def test_history_authorizes_only_project_completion_events(history, monkeypatch):
    client, path, ws, (first, last) = history
    other = (await client.post("/api/projects", json={"name": "other", "requirement": "test"})).json()["id"]
    assert (await client.get(f"/api/projects/{other}/deliveries/{first}/download")).status_code == 404
    assert (await client.get(f"{path}/deliveries/1/download")).status_code == 404
    monkeypatch.setattr(artifacts, "MAX_TOTAL_BYTES", 2)
    assert (await client.get(f"{path}/deliveries/{first}/download")).status_code == 413
    (ws / ".git").rename(ws / ".saved")
    (ws / ".git").symlink_to(ws / ".saved")
    assert (await client.get(f"{path}/deliveries/{last}/diff")).status_code == 409


async def test_publish_uses_verified_commit_even_if_workspace_is_dirty(history, monkeypatch):
    client, path, ws, _ = history
    import shutil

    async def capture(gh, data, body):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            assert z.read("src/页面.html") == b"new\n"
            assert "src/extra.py" not in z.namelist()
        return "https://github.com/example/demo"

    monkeypatch.setattr(shutil, "which", lambda name: "gh")
    monkeypatch.setattr(publish, "publish_snapshot", capture)
    response = await client.post(f"{path}/publish-github", json={"repo_name": "demo"})
    assert response.status_code == 200, response.content


def test_patch_budget_and_empty_files(monkeypatch):
    monkeypatch.setattr(deliveries, "PATCH_BUDGET", 40)
    rows = deliveries.compare({"x": b"a\n" * 200}, {"x": b"b\n" * 200, "z": b""})["files"]
    assert rows[0]["truncated"] and len(rows[0]["patch"]) == 40
    assert rows[1]["status"] == "added"


async def test_workspace_diff_tracks_disk_without_modifying_delivery(history):
    client, path, ws, (_, last) = history
    url = f"{path}/deliveries/{last}/workspace-diff"
    (ws / "src" / "added.txt").unlink()
    response = await client.get(url)
    assert response.headers["cache-control"] == "no-store"
    rows = {row["path"]: row for row in response.json()["files"]}
    assert {name: row["status"] for name, row in rows.items()} == {
        "src/页面.html": "modified", "src/extra.py": "added", "src/added.txt": "deleted",
    }
    assert "-new\n+unverified" in rows["src/页面.html"]["patch"]
    (ws / "src" / "页面.html").write_text("new\n")
    assert len((await client.get(url)).json()["files"]) == 2

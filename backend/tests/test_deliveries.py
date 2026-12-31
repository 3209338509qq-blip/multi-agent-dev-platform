"""Real Git objects under temporary workspaces, no external repositories."""
import asyncio
from base64 import b64encode
from hashlib import sha256
import io
import zipfile
from urllib.parse import unquote

import pytest
from fastapi import HTTPException
from httpx import AsyncClient, ASGITransport
from sqlalchemy.exc import OperationalError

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
        (src / "empty.txt").touch()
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
    async with database.async_session_factory() as db:
        assert resp.headers["x-delivery-commit"] == await deliveries.delivery_commit(db, ws.name, first)
    assert resp.headers["content-digest"] == f"sha-256=:{b64encode(sha256(resp.content).digest()).decode()}:"
    assert (await client.get(f"{path}/deliveries/{first}/download")).content == resp.content
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        assert z.namelist() == sorted(z.namelist())
        assert deliveries.archive({p: z.read(p) for p in reversed(z.namelist())}) == resp.content
        assert sorted(z.namelist()) == ["src/binary.bin", "src/empty.txt", "src/remove.py", "src/页面.html"]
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


@pytest.fixture
def requested_blobs(monkeypatch):
    requested = []
    git = deliveries._git

    async def observe(repo, *args, **kwargs):
        if args[0] == "cat-file":
            requested.extend(kwargs["data"].splitlines())
        return await git(repo, *args, **kwargs)

    monkeypatch.setattr(deliveries, "_git", observe)
    return requested


async def test_diff_reads_only_changed_objects_and_checks_both_versions(history, requested_blobs, monkeypatch):
    client, path, ws, (first, last) = history
    async with database.async_session_factory() as db:
        before, after = [await deliveries.delivery_commit(db, ws.name, seq) for seq in (first, last)]
    old, new = [await deliveries.snapshot(ws, commit) for commit in (before, after)]
    unchanged = (await deliveries.inventory(ws, before))["src/empty.txt"][0]
    requested_blobs.clear()
    url = f"{path}/deliveries/{last}/diff"
    response = await client.get(url, params={"base_seq": first})
    assert response.json() == deliveries.compare(old, new)
    assert requested_blobs and unchanged not in requested_blobs
    requested_blobs.clear()
    assert await deliveries.compare_commits(ws, after, after) == {"files": []}
    assert requested_blobs == []
    assert (await client.get(url)).json() == deliveries.compare({}, new)
    assert (await client.get(url, params={"base_seq": 1})).status_code == 404
    # Even unchanged files count against the size limits of each complete version.
    monkeypatch.setattr(artifacts, "MAX_FILES", 3)
    assert (await client.get(url, params={"base_seq": first})).status_code == 413


async def test_missing_git_blob_is_a_history_conflict(history):
    client, path, ws, (first, last) = history
    async with database.async_session_factory() as db:
        commit = await deliveries.delivery_commit(db, ws.name, first)
    oid = (await deliveries.inventory(ws, commit))["src/remove.py"][0].decode()
    (ws / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
    for suffix in (f"{first}/download", f"{first}/artifacts", f"{last}/diff?base_seq={first}"):
        assert (await client.get(f"{path}/deliveries/{suffix}")).status_code == 409


async def test_equal_git_objects_are_loaded_once_across_paths_and_versions(history, requested_blobs):
    _, _, ws, (_, last) = history
    async with database.async_session_factory() as db:
        before = await deliveries.delivery_commit(db, ws.name, last)
    (ws / "src/added.txt").rename(ws / "src/moved.txt")
    (ws / "src/copy.txt").write_bytes((ws / "src/moved.txt").read_bytes())
    ctx = AgentContext("git", ws.name, AgentRole.GIT, "commit", "", workspace_path=ws)
    result = await GitAgent().run(ctx)
    after = result.output_data["hash"]
    oid = (await deliveries.inventory(ws, before))["src/added.txt"][0]
    requested_blobs.clear()
    files = await deliveries.snapshot(ws, after)
    assert files["src/moved.txt"] == files["src/copy.txt"] == b"new"
    assert requested_blobs.count(oid) == 1
    requested_blobs.clear()
    changes = await deliveries.compare_commits(ws, after, before)
    assert requested_blobs.count(oid) == 1
    statuses = {row["path"]: row["status"] for row in changes["files"]}
    assert statuses["src/added.txt"] == "deleted"
    assert statuses["src/moved.txt"] == statuses["src/copy.txt"] == "added"


async def test_unreadable_evidence_does_not_publish_unverified_workspace(history):
    _, _, ws, (_, last) = history
    async with database.async_session_factory() as db:
        event = await db.get(Event, last)
        for malformed in (["bad payload"], {"delivery": None}, {"delivery": {"commit": "bad"}}):
            event.payload = malformed
            await db.flush()
            for seq in (last, None):
                with pytest.raises(HTTPException) as error:
                    await deliveries.delivery_commit(db, ws.name, seq)
                assert error.value.status_code == 409
        event.payload = {"legacy": True}
        await db.flush()
        assert await deliveries.delivery_commit(db, ws.name, None) is None


async def test_browse_and_download_individual_versions(history):
    client, path, ws, (first, last) = history
    old, new = (f"{path}/deliveries/{seq}" for seq in (first, last))
    listing = await client.get(old + "/artifacts")
    assert {row["path"]: row["size"] for row in listing.json()["files"]} == {
        "src/binary.bin": 2, "src/empty.txt": 0, "src/remove.py": 3, "src/页面.html": 4,
    }
    (ws / "src/binary.bin").write_bytes(b"\x00\x02")
    for url, text, binary in [
        (old, "old\n", b"\x00\xff"),
        (new, "new\n", b"\x00\x01"),
        (path, "unverified", b"\x00\x02"),
    ]:
        files = url + "/artifacts"
        download = (files if url == path else url) + "/download"
        for name, content in [("src/页面.html", text), ("src/empty.txt", "")]:
            preview = await client.get(files + "/file", params={"path": name})
            expected = {"path": name, "size": len(content.encode()), "content": content}
            if url == path:
                expected["revision"] = sha256(content.encode()).hexdigest()
            assert preview.json() == expected
            response = await client.get(download, params={"path": name})
            assert response.status_code == 200 and response.content == content.encode()
            disposition = unquote(response.headers["content-disposition"])
            assert disposition.startswith("attachment;") and name.split("/")[-1] in disposition
            assert response.headers["content-type"] == "application/octet-stream"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["cache-control"] == "no-store"
        params = {"path": "src/binary.bin"}
        assert (await client.get(files + "/file", params=params)).status_code == 415
        assert (await client.get(download, params=params)).content == binary
    assert (ws / "src/页面.html").read_text() == "unverified"


async def test_individual_delivery_files_obey_filters_and_limits(history, monkeypatch):
    client, path, _, (first, _) = history
    url = f"{path}/deliveries/{first}"
    for suffix in ["/artifacts/file", "/download"]:
        for name in ["", "src/.private", "../secret", "src/alias", "src/added.txt", "src/extra.py"]:
            assert (await client.get(url + suffix, params={"path": name})).status_code in {403, 404}
    params = {"path": "src/页面.html"}
    monkeypatch.setattr(artifacts, "MAX_PREVIEW_BYTES", 3)
    assert (await client.get(url + "/artifacts/file", params=params)).status_code == 413
    assert (await client.get(url + "/download", params=params)).content == b"old\n"
    monkeypatch.setattr(artifacts, "MAX_FILE_BYTES", 3)
    assert (await client.get(url + "/download", params=params)).status_code == 413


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
    foreign = f"/api/projects/{other}/deliveries/{first}"
    for suffix in ["/download", "/artifacts", "/artifacts/file?path=src/remove.py", "/download?path=src/remove.py"]:
        assert (await client.get(foreign + suffix)).status_code == 404
    assert (await client.get(f"{path}/deliveries/1/download")).status_code == 404
    monkeypatch.setattr(artifacts, "MAX_TOTAL_BYTES", 2)
    assert (await client.get(f"{path}/deliveries/{first}/download")).status_code == 413
    (ws / ".git").rename(ws / ".saved")
    (ws / ".git").symlink_to(ws / ".saved")
    assert (await client.get(f"{path}/deliveries/{last}/diff")).status_code == 409


async def test_disk_and_git_reads_release_the_db_connection(history, monkeypatch):
    client, path, _, (first, last) = history
    observed = set()
    read = artifacts.artifacts
    git = deliveries._git

    def check_disk(*args, **kwargs):
        observed.add("disk")
        assert database.engine.sync_engine.pool.checkedout() == 0
        return read(*args, **kwargs)

    async def check_git(*args, **kwargs):
        observed.add("git")
        assert database.engine.sync_engine.pool.checkedout() == 0
        return await git(*args, **kwargs)

    monkeypatch.setattr(artifacts, "artifacts", check_disk)
    monkeypatch.setattr(deliveries, "_git", check_git)
    for suffix in ("artifacts/download", f"deliveries/{last}/download",
                   f"deliveries/{last}/diff?base_seq={first}", f"deliveries/{last}/workspace-diff"):
        assert (await client.get(f"{path}/{suffix}")).status_code == 200
    assert observed == {"disk", "git"}


async def test_publish_uses_verified_commit_even_if_workspace_is_dirty(history, monkeypatch):
    client, path, ws, _ = history
    import shutil

    async def capture(gh, data, body):
        assert database.engine.sync_engine.pool.checkedout() == 0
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


async def test_fork_uses_historical_files_and_fresh_project_state(history):
    client, path, ws, (first, last) = history
    url = f"{path}/deliveries/{first}/fork"
    body = {"name": " 分支项目 ", "requirement": " 保留旧版，添加搜索 "}
    assert (await client.post(url, json={**body, "config": {"github_url": "fake"}})).status_code == 422
    assert (await client.post(url, json={**body, "requirement": " "})).status_code == 422
    assert (await client.post("/api/projects", json={**body, "config": {"forked_from": {}}})).status_code == 422
    response = await client.post(url, json=body)
    assert response.status_code == 201, response.text
    new = response.json()
    assert new["name"] == "分支项目" and new["status"] == "planning"
    assert set(new["config"]) == {"forked_from"}
    origin = new["config"]["forked_from"]
    assert origin["seq"] == first and origin["project_id"] == ws.name and len(origin["commit"]) >= 40
    root = ws.parent / new["id"]
    assert root != ws and not (root / ".git").exists()
    assert sorted(p.name for p in (root / "src").iterdir()) == ["binary.bin", "empty.txt", "remove.py", "页面.html"]
    assert (root / "src/binary.bin").read_bytes() == b"\x00\xff"
    assert (root / "src/页面.html").read_text() == "old\n"
    (root / "src/页面.html").write_text("independent")
    assert (ws / "src/页面.html").read_text() == "unverified"
    tasks = (await client.get("/api/projects/" + new["id"])).json()["tasks"]
    assert len(tasks) == 1 and tasks[0]["input_data"]["requirement"] == "保留旧版，添加搜索"
    assert (await client.post(f"/api/projects/{new['id']}/deliveries/{last}/fork", json=body)).status_code == 404


async def test_fork_replay_never_reseeds_an_edited_copy_or_switches_versions(history):
    client, path, ws, (first, last) = history
    headers = {"Idempotency-Key": "f" * 32}
    body = {"name": "复用", "requirement": "保留本地修改"}
    url = f"{path}/deliveries/{first}/fork"
    first_copy = await client.post(url, headers=headers, json=body)
    assert first_copy.status_code == 201
    root = ws.parent / first_copy.json()["id"]
    target = root / "src/页面.html"
    target.write_text("我的修改")
    retry = await client.post(url, headers=headers, json=body)
    assert retry.json() == first_copy.json()
    assert target.read_text() == "我的修改"
    for other in (f"{path}/deliveries/{last}/fork", "/api/projects"):
        assert (await client.post(other, headers=headers, json=body)).status_code == 409
    assert len((await client.get("/api/projects")).json()) == 2


async def test_fork_copy_failure_cleans_up(history, monkeypatch):
    from app.services import workspace_files
    client, path, ws, (first, _) = history
    original = workspace_files.create_binary

    def fail_after_first(root, relative, data):
        if (root / "src").exists():
            raise OSError("disk full")
        original(root, relative, data)

    monkeypatch.setattr(workspace_files, "create_binary", fail_after_first)
    body = {"name": "副本", "requirement": "添加搜索"}
    response = await client.post(f"{path}/deliveries/{first}/fork", json=body)
    assert response.status_code == 409
    assert list(ws.parent.iterdir()) == [ws]
    assert len((await client.get("/api/projects")).json()) == 1


async def test_fork_cannot_reuse_an_existing_directory(history, monkeypatch):
    from app.api import projects

    client, path, ws, (first, _) = history
    monkeypatch.setattr(projects, "_generate_id", lambda: ws.name)
    response = await client.post(f"{path}/deliveries/{first}/fork",
                                 json={"name": "副本", "requirement": "添加搜索"})
    assert response.status_code == 409
    assert (ws / "src/页面.html").read_text() == "unverified"
    assert (ws / ".git").is_dir()


async def test_concurrent_previews_only_open_stdin_for_batch_reads(history, monkeypatch):
    client, path, _, (first, _) = history
    spawn = asyncio.create_subprocess_exec
    inputs = []

    async def observe(*args, **kwargs):
        inputs.append(("ls-tree" in args, kwargs["stdin"]))
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe)
    url = f"{path}/deliveries/{first}/artifacts/file"
    replies = await asyncio.gather(*(client.get(url, params={"path": "src/页面.html"}) for _ in range(6)))
    assert all(r.status_code == 200 and r.json()["content"] == "old\n" for r in replies)
    assert inputs.count((True, asyncio.subprocess.DEVNULL)) == 6
    assert inputs.count((False, asyncio.subprocess.PIPE)) == 6


async def test_edit_requires_matching_preview_when_revision_supplied(history):
    client, path, ws, _ = history
    endpoint = f"{path}/artifacts/file"
    name = "src/页面.html"
    target = ws / name
    target.write_bytes("初稿\r\n".encode())
    preview = await client.get(endpoint, params={"path": name})
    revision = sha256(target.read_bytes()).hexdigest()
    edit = {"path": name, "content": "我的修改", "expected_revision": revision}
    target.write_text("另一个窗口")
    stale = await client.put(endpoint, json=edit)
    assert stale.status_code == 409
    assert target.read_text() == "另一个窗口"
    assert preview.json()["revision"] == revision
    assert preview.headers["cache-control"] == "no-store"
    assert (await client.put(endpoint, json={**edit, "expected_revision": ""})).status_code == 422

    edit["expected_revision"] = (await client.get(endpoint, params={"path": name})).json()["revision"]
    saved = await client.put(endpoint, json=edit)
    assert saved.status_code == 200
    assert saved.json()["revision"] == sha256(target.read_bytes()).hexdigest()
    assert saved.json()["content"] == target.read_text() == "我的修改"
    assert (await client.put(endpoint, json=edit)).status_code == 409
    target.unlink()
    assert (await client.put(endpoint, json=edit)).status_code == 409
    assert not target.exists()


@pytest.mark.parametrize("restore", [False, True])
async def test_workspace_changes_block_stale_project_actions(history, restore):
    client, path, ws, (_, last) = history
    target = ws / "src/added.txt"
    target.write_bytes(b"local")
    old = {"expected_updated_at": (await client.get(path)).json()["updated_at"]}
    edit = {"path": "src/added.txt", "expected_revision": sha256(b"local").hexdigest()}
    if restore:
        response = await client.post(f"{path}/deliveries/{last}/restore-file", json=edit)
    else:
        response = await client.put(path + "/artifacts/file", json={**edit, "content": "edited"})
    assert response.status_code == 200
    assert (await client.delete(path, params=old)).status_code == 409
    assert (await client.post(path + "/iterate", params=old, json={"feedback": "change"})).status_code == 409
    assert target.read_bytes() == (b"new" if restore else b"edited")
    fresh = (await client.get(path)).json()["updated_at"]
    assert fresh != old["expected_updated_at"]
    assert (await client.delete(path, params={"expected_updated_at": fresh})).status_code == 200


@pytest.mark.parametrize("restore", [False, True])
async def test_unavailable_version_store_cannot_publish_file(history, monkeypatch, restore):
    client, path, ws, (_, last) = history
    target = ws / "src/added.txt"
    target.write_bytes(b"local")
    before = (await client.get(path)).json()["updated_at"]
    edit = {"path": "src/added.txt", "expected_revision": sha256(b"local").hexdigest()}

    async def unavailable(self):
        raise OperationalError("UPDATE", {}, RuntimeError("sensitive database details"))

    async def save():
        if restore:
            return await client.post(f"{path}/deliveries/{last}/restore-file", json=edit)
        return await client.put(path + "/artifacts/file", json={**edit, "content": "edited"})

    with monkeypatch.context() as patch:
        patch.setattr(database.AsyncSession, "commit", unavailable)
        response = await save()
    assert response.status_code == 503
    assert "未写入" in response.json()["detail"] and "sensitive" not in response.text
    assert target.read_bytes() == b"local"
    assert (await client.get(path)).json()["updated_at"] == before
    assert (await save()).status_code == 200
    assert target.read_bytes() == (b"new" if restore else b"edited")


async def test_restore_rechecks_workspace_diff_including_binary_and_missing(history):
    client, path, ws, (_, last) = history
    endpoint = f"{path}/deliveries/{last}"
    binary = ws / "src/binary.bin"
    deleted = ws / "src/added.txt"
    binary.write_bytes(b"\0draft")
    deleted.unlink()

    async def revisions():
        response = await client.get(endpoint + "/workspace-diff")
        return {r["path"]: r["workspace_revision"] for r in response.json()["files"]}

    async def restore(file, versions):
        name = file.relative_to(ws).as_posix()
        return await client.post(endpoint + "/restore-file", json={"path": name, "expected_revision": versions[name]})

    stale = await revisions()
    assert stale["src/binary.bin"] == sha256(binary.read_bytes()).hexdigest()
    assert stale["src/added.txt"] == "missing"
    binary.write_bytes(b"\0later")
    deleted.touch()
    for file in (binary, deleted):
        assert (await restore(file, stale)).status_code == 409
    assert binary.read_bytes() == b"\0later" and deleted.read_bytes() == b""
    current = await revisions()
    assert (await restore(binary, current)).status_code == 200
    assert binary.read_bytes() == b"\x00\x01"
    deleted.unlink()
    assert (await restore(deleted, current)).status_code == 409
    assert not deleted.exists()
    assert (await restore(deleted, stale)).status_code == 200
    assert deleted.read_bytes() == b"new"


@pytest.mark.parametrize("exists", [True, False])
def test_checked_write_preserves_late_external_changes(tmp_path, monkeypatch, exists):
    from app.services import workspace_files

    target = tmp_path / "page.html"
    if exists:
        target.write_bytes(b"before")
    revision = sha256(b"before").hexdigest() if exists else "missing"
    install = workspace_files._install

    def change_after_check(*args, **kwargs):
        target.write_bytes(b"late local edit")
        return install(*args, **kwargs)

    monkeypatch.setattr(workspace_files, "_install", change_after_check)
    with pytest.raises(workspace_files.FileChanged):
        workspace_files.write_bytes(tmp_path, target.relative_to(tmp_path), b"replacement", expected_revision=revision)
    assert target.read_bytes() == b"late local edit"
    assert list(tmp_path.iterdir()) == [target]

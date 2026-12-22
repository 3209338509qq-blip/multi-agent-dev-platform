"""Tests for editing custom Agent Skills (v1.7.0)."""
import asyncio
from hashlib import sha256
import os

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.models import AgentRole
from app.skills import MAX_INSTRUCTION_BYTES, active_skills, custom_skills_dir, get_skill

SKILL = {
    "name": "v17-style",
    "title": "初始风格",
    "description": "初始说明",
    "roles": ["backend"],
    "instructions": "第一版规则",
}


@pytest.fixture
async def client(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "environ", {"WORKSPACE_ROOT": str(tmp_path)})
    config.get_settings.cache_clear()
    from app.api import skills

    app = FastAPI()
    app.include_router(skills.router)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as session:
            yield session
    finally:
        config.get_settings.cache_clear()


async def test_update_custom_skill_persists_and_updates_active_roles(client):
    created = await client.post("/api/skills", json=SKILL)
    assert created.status_code == 201

    updated = await client.put(
        "/api/skills/v17-style",
        json={
            "title": "更新后风格",
            "description": "更新后的简介",
            "roles": ["frontend", "review", "frontend"],
            "instructions": "第二版规则内容",
        },
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["name"] == "v17-style"
    assert body["title"] == "更新后风格"
    assert body["description"] == "更新后的简介"
    assert body["roles"] == ["frontend", "review"]
    assert body["builtin"] is False
    assert body["instructions"] == "第二版规则内容"

    detail = await client.get("/api/skills/v17-style")
    assert detail.status_code == 200
    assert detail.json() == body

    catalog_items = (await client.get("/api/skills")).json()
    listed = next(item for item in catalog_items if item["name"] == "v17-style")
    assert listed["title"] == "更新后风格"
    assert listed["roles"] == ["frontend", "review"]
    assert "instructions" not in listed

    assert active_skills(["v17-style"], AgentRole.BACKEND) == ()
    frontend_skills = active_skills(["v17-style"], AgentRole.FRONTEND)
    assert len(frontend_skills) == 1
    assert frontend_skills[0].instructions == "第二版规则内容"
    assert get_skill("v17-style").title == "更新后风格"


async def test_update_builtin_skill_forbidden(client):
    resp = await client.put(
        "/api/skills/acceptance-plan",
        json={
            "title": "篡改内置",
            "description": "不应允许",
            "roles": ["pm"],
            "instructions": "覆盖",
        },
    )
    assert resp.status_code == 403


@pytest.mark.parametrize("slug", ["nonexistent-skill", "invalid_slug"])
async def test_update_missing_or_invalid_slug_returns_404(client, slug):
    resp = await client.put(
        f"/api/skills/{slug}",
        json={
            "title": "标题",
            "description": "简介",
            "roles": ["backend"],
            "instructions": "规则",
        },
    )
    assert resp.status_code == 404


@pytest.mark.parametrize(
    "patch",
    [
        {"roles": ["invalid"]},
        {"roles": []},
        {"instructions": "   "},
        {"instructions": "字" * (MAX_INSTRUCTION_BYTES // 3 + 1)},
    ],
)
async def test_update_rejects_invalid_payloads(client, patch):
    assert (await client.post("/api/skills", json=SKILL)).status_code == 201
    payload = {
        "title": "更新标题",
        "description": "更新简介",
        "roles": ["backend"],
        "instructions": "合法规则",
        **patch,
    }
    resp = await client.put("/api/skills/v17-style", json=payload)
    assert resp.status_code == 422
    assert get_skill("v17-style").instructions == "第一版规则"


async def test_update_rejects_symlinked_skill_file_without_touching_target(client, tmp_path):
    external = tmp_path / "outside.md"
    external.write_text("external sentinel", encoding="utf-8")

    skill_dir = custom_skills_dir() / "v17-link"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").symlink_to(external)

    resp = await client.put(
        "/api/skills/v17-link",
        json={
            "title": "越权写入",
            "description": "测试软链接",
            "roles": ["backend"],
            "instructions": "恶意覆盖",
        },
    )
    assert resp.status_code == 404
    assert external.read_text(encoding="utf-8") == "external sentinel"


async def test_update_failed_replace_preserves_original_and_cleans_temp(client, monkeypatch):
    assert (await client.post("/api/skills", json=SKILL)).status_code == 201
    skill_file = custom_skills_dir() / "v17-style" / "SKILL.md"
    before = skill_file.read_bytes()

    def fail_replace(src, dst, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "replace", fail_replace)
    resp = await client.put(
        "/api/skills/v17-style",
        json={
            "title": "失败修改",
            "description": "失败简介",
            "roles": ["frontend"],
            "instructions": "新指令",
        },
    )
    assert resp.status_code == 500
    assert skill_file.read_bytes() == before
    assert list(skill_file.parent.iterdir()) == [skill_file]


async def test_same_revision_only_allows_one_writer_and_rejects_stale_delete(client):
    created = (await client.post("/api/skills", json=SKILL)).json()
    path = "/api/skills/" + SKILL["name"]
    file = custom_skills_dir() / SKILL["name"] / "SKILL.md"
    revision = sha256(file.read_bytes()).hexdigest()
    updates = await asyncio.gather(*[
        client.put(path, json={**SKILL, "instructions": f"修改 {i}", "expected_revision": revision})
        for i in range(5)
    ])
    assert sorted(response.status_code for response in updates) == [200, 409, 409, 409, 409]
    winner = next(response.json() for response in updates if response.status_code == 200)
    assert created["revision"] == revision != winner["revision"]
    assert winner["revision"] == sha256(file.read_bytes()).hexdigest()
    listed = next(item for item in (await client.get("/api/skills")).json() if item["name"] == SKILL["name"])
    assert listed["revision"] == winner["revision"] and "instructions" not in listed
    assert (await client.delete(path, params={"expected_revision": revision})).status_code == 409
    assert (await client.get(path)).json() == winner
    assert (await client.delete(path, params={"expected_revision": winner["revision"]})).status_code == 200
    assert (await client.put(path, json={**SKILL, "expected_revision": revision})).status_code == 409
    assert not file.exists()


async def test_revision_covers_external_metadata_changes_and_preserves_inflight_skills(client):
    created = (await client.post("/api/skills", json=SKILL)).json()
    path = "/api/skills/" + SKILL["name"]
    skill, = active_skills([SKILL["name"]], AgentRole.BACKEND)
    file = skill.file_path
    changed = file.read_bytes().replace(b"backend", b"frontend")
    file.write_bytes(changed)
    stale = await client.put(path, json={**SKILL, "expected_revision": created["revision"]})
    assert stale.status_code == 409 and file.read_bytes() == changed
    assert skill.roles == (AgentRole.BACKEND,) and skill.instructions == SKILL["instructions"]
    assert not active_skills([SKILL["name"]], AgentRole.BACKEND)
    assert (await client.get(path)).json()["revision"] == sha256(changed).hexdigest()


async def test_malformed_revision_cannot_fall_back_to_unconditional_write(client):
    created = (await client.post("/api/skills", json=SKILL)).json()
    path = "/api/skills/" + SKILL["name"]
    invalid = {"expected_revision": "missing"}
    assert (await client.put(path, json={**SKILL, "title": "错误覆盖", **invalid})).status_code == 422
    assert (await client.delete(path, params=invalid)).status_code == 422
    assert (await client.get(path)).json() == created


async def test_custom_snapshot_reads_crlf_and_skips_invalid_siblings(client):
    await client.post("/api/skills", json=SKILL)
    root = custom_skills_dir()
    file = root / SKILL["name"] / "SKILL.md"
    legacy = file.read_bytes().replace(b"\n", b"\r\n")
    file.write_bytes(legacy)
    malformed = root / "broken-skill"
    malformed.mkdir()
    (malformed / "SKILL.md").write_bytes(b"---\nname: [invalid\n---\nbody")
    linked = root / "linked-skill"
    linked.symlink_to(file.parent, target_is_directory=True)
    custom = [item for item in (await client.get("/api/skills")).json() if not item["builtin"]]
    assert [item["name"] for item in custom] == [SKILL["name"]]
    assert custom[0]["revision"] == sha256(legacy).hexdigest()
    assert get_skill(SKILL["name"]).instructions == SKILL["instructions"]


async def test_direct_lookup_does_not_scan_other_skills(client, monkeypatch):
    from pathlib import Path
    from app.skills import validate_skill_ids

    await client.post("/api/skills", json=SKILL)
    root = custom_skills_dir()
    original = Path.iterdir

    def prevent_scan(directory):
        if directory == root:
            pytest.fail("A single skill lookup enumerated the entire custom catalog")
        return original(directory)

    monkeypatch.setattr(Path, "iterdir", prevent_scan)
    assert (await client.get("/api/skills/" + SKILL["name"])).status_code == 200
    validate_skill_ids([SKILL["name"]])
    assert active_skills([SKILL["name"], SKILL["name"], "../other", {}], AgentRole.BACKEND) == (
        get_skill(SKILL["name"]),
    )

"""Exercise the settings and skills routers without real credentials or model calls."""
import asyncio
import os
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.skills import MAX_INSTRUCTION_BYTES, custom_skills_dir, get_skill

URL = "https://original.invalid/v1"
KEY = "example-key-for-tests"
CONFIG = {"llm_base_url": URL, "llm_model": "test-model"}
SKILL = {
    "name": "api-example", "title": "示例", "description": "说明",
    "roles": ["backend"], "instructions": "规则",
}


@pytest.fixture
async def client(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        f"# keep\nLLM_BASE_URL={URL}\nLLM_API_KEY={KEY}\n"
        "export llm_model=old\nSANDBOX_BACKEND=docker\nMAX_PARALLEL_TASKS=4\n"
        'CUSTOM="line 1\nLLM_MODEL=not-a-setting\nline 3"', encoding="utf-8",
    )
    monkeypatch.setattr(os, "environ", {"WORKSPACE_ROOT": str(tmp_path)})
    monkeypatch.setattr(config, "ENV_FILE", env)
    config.get_settings.cache_clear()
    from app.api import skills, system

    monkeypatch.setattr(system.registry_module, "_registry", None)
    monkeypatch.setattr(system, "OpenAICompatProvider", lambda **kwargs: pytest.fail("unexpected provider"))
    app = FastAPI()
    app.include_router(system.router)
    app.include_router(skills.router)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as session:
            yield session
    finally:
        config.get_settings.cache_clear()


async def test_compose_recreation_preserves_settings_and_endpoint_binding(client, monkeypatch):
    monkeypatch.setattr(config, "IN_COMPOSE", True)
    monkeypatch.setattr(config, "ENV_FILE", config.ENV_FILE.parent / "data" / "settings.env")
    os.environ.update(LLM_API_KEY=KEY, LLM_BASE_URL=URL, LLM_MODEL="bootstrap", REDIS_URL="redis://redis")
    assert (await client.put("/api/system/config", json={**CONFIG, "sandbox_backend": "docker"})).status_code == 422
    saved = await client.put("/api/system/config", json=CONFIG)
    assert saved.json()["compose_mode"] and saved.json()["has_api_key"]
    assert KEY not in config.ENV_FILE.read_text() and KEY not in saved.text
    assert os.environ["LLM_MODEL"] == "bootstrap"
    config.ENV_FILE.write_text(config.ENV_FILE.read_text() + "REDIS_URL=redis://wrong\n")
    config.get_settings.cache_clear()
    assert config.get_settings().llm_model == CONFIG["llm_model"]
    assert config.get_settings().llm_api_key == KEY
    assert config.get_settings().redis_url == "redis://redis"

    os.environ.update(LLM_BASE_URL="https://other.invalid/v1", LLM_API_KEY="rotated")
    config.get_settings.cache_clear()
    assert config.get_settings().llm_base_url == URL
    assert config.get_settings().llm_api_key == ""
    saved = await client.put("/api/system/config", json={**CONFIG, "llm_api_key": "saved-key"})
    assert saved.status_code == 200 and "saved-key" not in saved.text
    config.get_settings.cache_clear()
    assert config.get_settings().llm_api_key == "saved-key"


async def test_changed_key_blocks_old_settings_writes_probes_and_removal(client):
    current = await client.get("/api/system/config")
    assert current.headers["cache-control"] == "no-store"
    old = current.json()["revision"]
    assert KEY not in current.text
    body = {**CONFIG, "expected_revision": old}
    saved = await client.put("/api/system/config", json={**body, "llm_api_key": "updated-credential"})
    assert saved.status_code == 200 and "updated-credential" not in saved.text
    assert saved.json()["revision"] != old
    before = config.ENV_FILE.read_bytes()
    for response in (
        await client.put("/api/system/config", json={**body, "llm_model": "stale"}),
        await client.post("/api/system/test-llm", json=body),
        await client.delete("/api/system/config/api-key", params={"expected_revision": old}),
    ):
        assert response.status_code == 409
        assert "updated-credential" not in response.text and KEY not in response.text
    assert config.ENV_FILE.read_bytes() == before
    assert config.get_settings().llm_api_key == "updated-credential"


@pytest.mark.parametrize("compose", [False, True])
async def test_forget_key_persists_even_with_compose_bootstrap(client, monkeypatch, compose):
    if compose:
        monkeypatch.setattr(config, "IN_COMPOSE", True)
        monkeypatch.setattr(config, "ENV_FILE", config.ENV_FILE.parent / "data" / "settings.env")
        os.environ.update(LLM_API_KEY=KEY, LLM_BASE_URL=URL, LLM_MODEL="bootstrap")
    before = (await client.get("/api/system/config")).json()
    assert before["has_api_key"]
    url = "/api/system/config/api-key"
    assert (await client.delete(url)).status_code == 422
    result = await client.delete(url, params={"expected_revision": before["revision"]})
    assert result.status_code == 200 and KEY not in result.text
    after = result.json()
    assert after["revision"] != before["revision"]
    assert after == {**before, "has_api_key": False, "revision": after["revision"]}
    assert KEY not in config.ENV_FILE.read_text()
    config.get_settings.cache_clear()
    assert not config.get_settings().llm_api_key
    assert (await client.post("/api/system/test-llm", json=CONFIG)).status_code == 422
    if compose:
        assert os.environ["LLM_API_KEY"] == KEY


async def test_config_preserves_omitted_options_and_dotenv_literals(client):
    model = 'model #1 "quoted" \\t'
    changed = await client.put("/api/system/config", json={**CONFIG, "llm_model": model})
    assert changed.status_code == 200
    assert KEY not in changed.text
    assert changed.json()["llm_model"] == model
    assert changed.json()["sandbox_backend"] == "docker"
    assert changed.json()["max_parallel_tasks"] == 4
    config.get_settings.cache_clear()
    assert config.get_settings().llm_model == model
    assert config.get_settings().llm_api_key == KEY
    text = config.ENV_FILE.read_text()
    assert '# keep' in text and 'CUSTOM="line 1\nLLM_MODEL=not-a-setting\nline 3"' in text
    assert config.ENV_FILE.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("payload", [
    {"llm_base_url": "https://other.invalid/v1"},
    {"llm_base_url": URL + "/another"},
    {"llm_base_url": "http://original.invalid/v1"},
    {"llm_model": "${LLM_API_KEY}"},
    {"llm_model": "name\nDEBUG_MAX_ROUNDS=0"},
    {"llm_api_key": KEY * 40},
    {"llm_api_key": KEY + "\r\n"},
    {"llm_api_key": {"value": KEY}},
])
async def test_invalid_or_changed_endpoint_leaves_settings_intact(client, payload):
    before = config.ENV_FILE.read_bytes()
    for method, endpoint in [("PUT", "config"), ("POST", "test-llm")]:
        response = await client.request(method, "/api/system/" + endpoint, json={**CONFIG, **payload})
        assert response.status_code == 422
        assert KEY not in response.text
    assert config.ENV_FILE.read_bytes() == before


async def test_missing_required_fields_do_not_echo_the_key(client):
    result = await client.put("/api/system/config", json={"llm_api_key": KEY})
    assert result.status_code == 422
    assert KEY not in result.text
    assert "llm_base_url" in result.text


async def test_failed_atomic_replace_preserves_previous_config(client, monkeypatch):
    previous = config.get_settings()
    before = config.ENV_FILE.read_bytes()

    def deny_replace(src, dest):
        raise PermissionError("write denied")

    monkeypatch.setattr(os, "replace", deny_replace)
    result = await client.put("/api/system/config", json={**CONFIG, "llm_api_key": "replacement-key"})
    assert result.status_code == 500
    assert config.get_settings() is previous
    assert config.ENV_FILE.read_bytes() == before
    assert not list(config.ENV_FILE.parent.glob(".env-*.tmp"))


async def test_provider_uses_only_the_expected_credential_and_redacts_output(client, monkeypatch):
    from app.api import system

    calls = []

    class Provider:
        def __init__(self, **kwargs):
            self.key = kwargs["api_key"]
            calls.append((kwargs["base_url"], self.key))

        async def generate(self, *args, **kwargs):
            if self.key == KEY:
                return SimpleNamespace(model="echo", text="Echo " + KEY)
            raise RuntimeError("provider echoed " + self.key)

        async def close(self):
            calls.append("closed")

    monkeypatch.setattr(system, "OpenAICompatProvider", Provider)
    result = await client.post("/api/system/test-llm", json={"llm_base_url": URL + "/"})
    assert result.json()["ok"] and KEY not in result.text
    new = {**CONFIG, "llm_base_url": "https://new.invalid/v1", "llm_api_key": "new-example-key"}
    result = await client.post("/api/system/test-llm", json=new)
    assert not result.json()["ok"] and new["llm_api_key"] not in result.text
    assert calls == [(URL + "/", KEY), "closed", (new["llm_base_url"], new["llm_api_key"]), "closed"]
    assert config.get_settings().llm_api_key == KEY
    result = await client.put("/api/system/config", json=new)
    assert result.status_code == 200 and new["llm_api_key"] not in result.text
    assert config.get_settings().llm_api_key == new["llm_api_key"]


@pytest.mark.parametrize("status,code,hint", [
    (401, "invalid_api_key", "登录状态"),
    (413, "too_large", "缩短输入"),
    (429, "rate_limit_exceeded", "请求过于频繁"),
    (429, "insufficient_quota", "额度不足"),
    (502, "bad_gateway", "本地中转"),
    (503, "unavailable", "暂不可用"),
    (504, "timeout", "上游响应超时"),
])
async def test_connection_probe_returns_safe_actionable_model_errors(client, monkeypatch, status, code, hint):
    from app.api import system
    from app.llm.openai_compat import OpenAICompatProvider

    def fail(request):
        return httpx.Response(status, json={"error": {"code": code, "message": "upstream echoed " + KEY}})

    def provider(**kwargs):
        instance = OpenAICompatProvider(**{**kwargs, "max_retries": 0})
        instance._client = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(fail))
        return instance

    monkeypatch.setattr(system, "OpenAICompatProvider", provider)
    response = await client.post("/api/system/test-llm", json=CONFIG)
    assert response.status_code == 200 and not response.json()["ok"]
    assert f"HTTP {status}" in response.json()["error"] and hint in response.json()["error"]
    assert KEY not in response.text and "upstream echoed" not in response.text


async def test_skill_exact_byte_limit_and_snapshot(client):
    body = "字" * (MAX_INSTRUCTION_BYTES // 3) + "a"
    rejected = await client.post("/api/skills", json={**SKILL, "instructions": body + "a"})
    assert rejected.status_code == 422
    created = await client.post("/api/skills", json={**SKILL, "instructions": body})
    assert created.status_code == 201
    assert created.json()["instructions"] == body
    detail = await client.get("/api/skills/api-example")
    assert detail.json() == created.json()
    selected = get_skill(SKILL["name"])
    assert (await client.delete("/api/skills/api-example")).status_code == 200
    assert selected.instructions == body
    assert get_skill(SKILL["name"]) is None


async def test_simultaneous_creates_have_one_winner(client):
    results = await asyncio.gather(*[
        client.post("/api/skills", json={**SKILL, "instructions": str(i)}) for i in range(8)
    ])
    assert sorted(res.status_code for res in results) == [201] + [422] * 7
    winner = next(res.json() for res in results if res.status_code == 201)
    assert (await client.get("/api/skills/api-example")).json() == winner
    assert [p.name for p in custom_skills_dir().iterdir()] == [SKILL["name"]]


async def test_skills_avoid_symlinks_and_unrelated_data(client, tmp_path):
    root = custom_skills_dir()
    other = tmp_path / "other"
    other.mkdir()
    root.symlink_to(other, target_is_directory=True)
    assert (await client.post("/api/skills", json=SKILL)).status_code == 422
    assert not list(other.iterdir())
    root.unlink()
    assert (await client.post("/api/skills", json=SKILL)).status_code == 201
    extra = root / SKILL["name"] / "notes.txt"
    extra.write_text("keep")
    assert (await client.delete("/api/skills/api-example")).status_code == 403
    assert extra.read_text() == "keep"
    assert get_skill(SKILL["name"]) is not None

@pytest.mark.parametrize("compose", [False, True])
async def test_split_tests_is_opt_in_strict_and_preserved_across_hot_reload(client, monkeypatch, compose):
    if compose:
        monkeypatch.setattr(config, "IN_COMPOSE", True)
        monkeypatch.setattr(config, "ENV_FILE", config.ENV_FILE.parent / "data" / "settings.env")
        os.environ.update(LLM_API_KEY=KEY, LLM_BASE_URL=URL)
    path = "/api/system/config"
    assert (await client.get(path)).json()["backend_split_tests"] is False
    for value in (1, "true", None):
        rejected = await client.put(path, json=dict(CONFIG, backend_split_tests=value))
        assert rejected.status_code == 422
    saved = await client.put(path, json=dict(CONFIG, backend_split_tests=True))
    assert saved.json()["backend_split_tests"] is True and KEY not in saved.text
    config.get_settings.cache_clear()
    assert config.get_settings().backend_split_tests
    unchanged = await client.put(path, json=CONFIG)
    assert unchanged.json()["backend_split_tests"] is True
    disabled = await client.put(path, json=dict(CONFIG, backend_split_tests=False))
    assert disabled.json()["backend_split_tests"] is False
    assert config.get_settings().llm_api_key == KEY

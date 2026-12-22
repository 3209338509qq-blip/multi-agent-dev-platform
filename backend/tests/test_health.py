"""健康检查与配置加载的冒烟测试。"""
import pytest
from httpx import ASGITransport, AsyncClient

from app.config import Settings, get_settings
from app.main import app
from app.services import readiness


@pytest.mark.asyncio
async def test_health_endpoint():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "multi-agent-dev-platform"
    assert body["version"]


def test_settings_defaults():
    """默认配置必须可用（无 .env 时也能启动，保证本地零配置跑通）。"""
    s = Settings(_env_file=None)
    assert s.llm_provider == "openai_compatible"
    assert s.task_max_retries == 2
    assert s.debug_max_rounds == 3
    assert s.sandbox_backend in {"local", "docker"}
    assert s.database_url.startswith("sqlite+")


def test_settings_cached_singleton():
    assert get_settings() is get_settings()


@pytest.mark.parametrize("redis_url,db_ok,redis_ok,code", [
    ("", True, None, 200),
    ("redis://redis", True, True, 200),
    ("redis://redis", False, True, 503),
    ("redis://redis", True, False, 503),
])
async def test_readiness(monkeypatch, redis_url, db_ok, redis_ok, code):
    async def database_probe():
        if not db_ok:
            raise RuntimeError("sensitive connection details")
        return True

    async def redis_probe():
        if redis_ok is None:
            pytest.fail("Redis is optional")
        return redis_ok

    monkeypatch.setattr(get_settings(), "redis_url", redis_url)
    monkeypatch.setattr(readiness, "_database_ready", database_probe)
    monkeypatch.setattr(readiness, "_redis_ready", redis_probe)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/health/ready")
        assert (await client.get("/health")).status_code == 200
    assert resp.status_code == code
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json() == {
        "status": "ready" if code == 200 else "unavailable",
        "checks": {
            "database": "ok" if db_ok else "error",
            "redis": "disabled" if not redis_url else "ok" if redis_ok else "error",
        },
    }


async def test_preview_origin_cannot_run_platform_commands():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000") as client:
        for origin in ("null", "http://127.0.0.1:45670", "https://example.invalid"):
            result = await client.post("/api/projects", headers={"Origin": origin}, json={})
            assert result.status_code == 403
        for origin in ("http://127.0.0.1:8000", "http://localhost:5173"):
            result = await client.post("/api/projects", headers={"Origin": origin}, json={})
            assert result.status_code == 422  # allowed through to normal body validation

"""系统状态、热更新模型配置与连通性测试 API（绝不返回明文密钥）。"""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from shutil import which

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import __version__
from app.agents import registry as registry_module
from app.agents.registry import ModelConfigurationError, _validate_model_settings
from app import config as config_module
from app.config import get_settings
from app.llm import ChatMessage
from app.llm.openai_compat import OpenAICompatProvider

router = APIRouter(prefix="/api/system", tags=["system"])

_UNSAFE_ENV_CHARS = re.compile(r"[\r\n\x00]")


class SystemConfigUpdate(BaseModel):
    llm_base_url: str = Field(..., min_length=1, max_length=500)
    llm_model: str = Field(..., min_length=1, max_length=200)
    llm_api_key: str | None = Field(default=None, max_length=500)
    sandbox_backend: str = Field(default="local", pattern=r"^(local|docker)$")
    debug_max_rounds: int = Field(default=3, ge=0, le=10)
    project_token_budget: int = Field(default=600_000, ge=0, le=50_000_000)
    max_parallel_tasks: int = Field(default=2, ge=1, le=8)


class LLMTestRequest(BaseModel):
    llm_base_url: str | None = Field(default=None, max_length=500)
    llm_model: str | None = Field(default=None, max_length=200)
    llm_api_key: str | None = Field(default=None, max_length=500)


def _validate_base_url(raw: str) -> str:
    cleaned = raw.strip()
    if _UNSAFE_ENV_CHARS.search(cleaned):
        raise HTTPException(422, "模型地址包含非法控制字符")
    try:
        url = httpx.URL(cleaned)
    except httpx.InvalidURL:
        raise HTTPException(422, "模型地址无效，请填写 http(s):// 开头的完整地址") from None
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
        raise HTTPException(422, "模型地址无效，请填写 http(s):// 开头的完整地址")
    return cleaned


def _write_env_updates(env_path: Path, updates: dict[str, str]) -> None:
    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    seen: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in updates:
                new_lines.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        new_lines.append(line)
    for key, val in updates.items():
        if key not in seen:
            new_lines.append(f"{key}={val}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=str(env_path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(new_lines) + "\n")
        os.replace(tmp_name, env_path)
    except Exception:
        with suppress(OSError):
            os.unlink(tmp_name)
        raise


async def _check_github_cli() -> dict[str, object]:
    gh = which("gh")
    if not gh:
        return {"cli_available": False, "authenticated": False, "account": None}
    try:
        proc = await asyncio.create_subprocess_exec(
            gh, "auth", "status",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()
            return {"cli_available": True, "authenticated": False, "account": None}
        text = stdout.decode("utf-8", errors="replace")
        authenticated = proc.returncode == 0
        match = re.search(r"account\s+([A-Za-z0-9-]+)", text)
        return {
            "cli_available": True,
            "authenticated": authenticated,
            "account": match.group(1) if authenticated and match else None,
        }
    except OSError:
        return {"cli_available": False, "authenticated": False, "account": None}


@router.get("/status")
async def system_status() -> dict[str, object]:
    settings = get_settings()
    llm_error: str | None = None
    configured = True
    try:
        _validate_model_settings(settings)
    except ModelConfigurationError as exc:
        configured = False
        llm_error = str(exc)

    base_host = None
    try:
        base_host = httpx.URL(settings.llm_base_url.strip()).host
    except httpx.InvalidURL:
        base_host = None

    from app.sandbox import is_docker_available
    github, docker_ready = await asyncio.gather(_check_github_cli(), is_docker_available())
    return {
        "version": __version__,
        "sandbox_backend": settings.sandbox_backend,
        "docker_available": docker_ready,
        "debug_max_rounds": settings.debug_max_rounds,
        "llm": {
            "configured": configured,
            "provider": settings.llm_provider.strip(),
            "model": settings.llm_model.strip(),
            "base_url_host": base_host,
            "error": llm_error,
        },
        "github": github,
    }


@router.get("/config")
async def get_system_config() -> dict[str, object]:
    settings = get_settings()
    return {
        "llm_provider": settings.llm_provider.strip(),
        "llm_base_url": settings.llm_base_url.strip(),
        "llm_model": settings.llm_model.strip(),
        "has_api_key": bool(settings.llm_api_key.strip()),
        "sandbox_backend": settings.sandbox_backend.strip(),
        "debug_max_rounds": settings.debug_max_rounds,
        "project_token_budget": settings.project_token_budget,
        "max_parallel_tasks": settings.max_parallel_tasks,
    }


@router.put("/config")
async def update_system_config(body: SystemConfigUpdate) -> dict[str, object]:
    base_url = _validate_base_url(body.llm_base_url)
    model = body.llm_model.strip()
    if not model or _UNSAFE_ENV_CHARS.search(model):
        raise HTTPException(422, "模型名称无效")

    updates = {
        "LLM_PROVIDER": "openai_compatible",
        "LLM_BASE_URL": base_url,
        "LLM_MODEL": model,
        "SANDBOX_BACKEND": body.sandbox_backend,
        "DEBUG_MAX_ROUNDS": str(body.debug_max_rounds),
        "PROJECT_TOKEN_BUDGET": str(body.project_token_budget),
        "MAX_PARALLEL_TASKS": str(body.max_parallel_tasks),
    }
    if body.llm_api_key is not None and body.llm_api_key.strip():
        key = body.llm_api_key.strip()
        if _UNSAFE_ENV_CHARS.search(key):
            raise HTTPException(422, "API Key 包含非法字符")
        updates["LLM_API_KEY"] = key

    _write_env_updates(config_module.ENV_FILE, updates)
    # 同步热更新环境变量覆盖（若启动进程时外部环境注入过同名变量）
    for k, v in updates.items():
        if k in os.environ:
            os.environ[k] = v

    get_settings.cache_clear()
    registry_module._registry = None
    return await get_system_config()


@router.post("/test-llm")
async def test_llm_connection(body: LLMTestRequest | None = None) -> dict[str, object]:
    settings = get_settings()
    raw_url = (body.llm_base_url if body and body.llm_base_url else settings.llm_base_url).strip()
    base_url = _validate_base_url(raw_url)
    model = (body.llm_model if body and body.llm_model else settings.llm_model).strip()
    api_key = (body.llm_api_key if body and body.llm_api_key and body.llm_api_key.strip() else settings.llm_api_key).strip()

    if not api_key:
        raise HTTPException(422, "未配置 API Key，请先填写后再测试连通性")
    if not model:
        raise HTTPException(422, "未配置模型名称")

    provider = OpenAICompatProvider(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout=15.0,
        max_retries=1,
    )
    t0 = time.monotonic()
    try:
        resp = await provider.generate(
            [ChatMessage(role="user", content="Reply with OK")],
            max_tokens=8,
            temperature=0.0,
            timeout=15.0,
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": True,
            "model": resp.model or model,
            "latency_ms": latency_ms,
            "reply": (resp.text or "").strip()[:80],
        }
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": False,
            "model": model,
            "latency_ms": latency_ms,
            "error": str(exc)[:300],
        }
    finally:
        await provider.close()

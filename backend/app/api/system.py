"""系统状态、热更新模型配置与连通性测试 API（绝不返回明文密钥）。"""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from shutil import which

import httpx
from dotenv.parser import parse_stream
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, field_validator

from app import __version__
from app.agents import registry as registry_module
from app.agents.registry import ModelConfigurationError, _validate_model_settings
from app import config as config_module
from app.config import get_settings
from app.llm import ChatMessage
from app.llm.openai_compat import ModelHTTPError, OpenAICompatProvider


class _SystemRoute(APIRoute):
    """Missing fields can cause FastAPI to echo the entire credentials payload."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def redact_validation_errors(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                errors = [
                    {key: error[key] for key in ("loc", "msg", "type")}
                    for error in exc.errors()
                ]
                raise HTTPException(422, errors) from None

        return redact_validation_errors


router = APIRouter(prefix="/api/system", tags=["system"], route_class=_SystemRoute)

# python-dotenv expands ${...} even inside quoted values.
_UNSAFE_ENV_CHARS = re.compile(r"[\x00-\x1f\x7f]|\$\{")


class _KeyInput(BaseModel):
    llm_api_key: str | None = Field(default=None, max_length=500, repr=False)
    expected_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")

    @field_validator("llm_api_key")
    @classmethod
    def check_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.isascii() or _UNSAFE_ENV_CHARS.search(value):
            raise HTTPException(422, "API Key 格式无效，请检查是否包含非法字符")
        return value.strip() or None


class SystemConfigUpdate(_KeyInput):
    llm_base_url: str = Field(..., min_length=1, max_length=500)
    llm_model: str = Field(..., min_length=1, max_length=200)
    sandbox_backend: str = Field(default="local", pattern=r"^(local|docker)$")
    debug_max_rounds: int = Field(default=3, ge=0, le=10)
    project_token_budget: int = Field(default=600_000, ge=0, le=50_000_000)
    max_parallel_tasks: int = Field(default=2, ge=1, le=8)
    backend_split_tests: bool = Field(default=False, strict=True)


class LLMTestRequest(_KeyInput):
    llm_base_url: str | None = Field(default=None, max_length=500)
    llm_model: str | None = Field(default=None, max_length=200)


def _validate_base_url(raw: str) -> str:
    cleaned = raw.strip()
    if _UNSAFE_ENV_CHARS.search(raw) or re.search(r"\s", cleaned):
        raise HTTPException(422, "模型地址包含非法字符")
    try:
        url = httpx.URL(cleaned)
    except httpx.InvalidURL:
        raise HTTPException(422, "模型地址无效，请填写 http(s):// 开头的完整地址") from None
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
        raise HTTPException(422, "模型地址无效，请填写 http(s):// 开头的完整地址")
    return cleaned


def _validate_model(raw: str) -> str:
    if not raw.strip() or _UNSAFE_ENV_CHARS.search(raw):
        raise HTTPException(422, "模型名称无效")
    return raw.strip()


def _require_key_for_new_endpoint(base_url: str, key: str | None) -> None:
    settings = get_settings()
    if (not key and settings.llm_api_key.strip()
            and base_url.rstrip("/") != settings.llm_base_url.strip().rstrip("/")):
        raise HTTPException(422, "模型地址已更改，请重新输入该地址的 API Key")


def _env_line(key: str, value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_./:+-]+", value):
        value = json.dumps(value, ensure_ascii=False)
    return f"{key}={value}\n"


def _write_env_updates(env_path: Path, updates: dict[str, str]) -> None:
    seen: set[str] = set()
    new_lines: list[str] = []
    if env_path.is_file():
        with env_path.open(encoding="utf-8") as stream:
            for binding in parse_stream(stream):
                key = (binding.key or "").upper()
                if key in updates:
                    new_lines.append(_env_line(key, updates[key]))
                    seen.add(key)
                else:
                    new_lines.append(binding.original.string)
    if new_lines and not new_lines[-1].endswith("\n"):
        new_lines.append("\n")
    for key, val in updates.items():
        if key not in seen:
            new_lines.append(_env_line(key, val))

    env_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=str(env_path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.writelines(new_lines)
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


def _check_revision(expected: str | None) -> None:
    if expected is not None and expected != get_settings().revision:
        raise HTTPException(409, "模型设置已变化或服务已重启。请重新读取设置后再操作。")


def _public_config() -> dict[str, object]:
    settings = get_settings()
    return {
        "revision": settings.revision,
        "compose_mode": config_module.IN_COMPOSE,
        "llm_provider": settings.llm_provider.strip(),
        "llm_base_url": settings.llm_base_url.strip(),
        "llm_model": settings.llm_model.strip(),
        "has_api_key": bool(settings.llm_api_key.strip()),
        "sandbox_backend": settings.sandbox_backend.strip(),
        "debug_max_rounds": settings.debug_max_rounds,
        "project_token_budget": settings.project_token_budget,
        "max_parallel_tasks": settings.max_parallel_tasks,
        "backend_split_tests": settings.backend_split_tests,
    }


@router.get("/config")
async def get_system_config(response: Response) -> dict[str, object]:
    # Protect this endpoint even when another application mounts only the router.
    response.headers["Cache-Control"] = "no-store"
    return _public_config()


@router.put("/config")
async def update_system_config(body: SystemConfigUpdate) -> dict[str, object]:
    _check_revision(body.expected_revision)
    if config_module.IN_COMPOSE and body.sandbox_backend == "docker":
        raise HTTPException(422, "Compose 后端未连接宿主 Docker，请在本机启动平台使用 Docker 沙箱")
    base_url = _validate_base_url(body.llm_base_url)
    model = _validate_model(body.llm_model)
    _require_key_for_new_endpoint(base_url, body.llm_api_key)

    updates = {
        "LLM_PROVIDER": "openai_compatible",
        "LLM_BASE_URL": base_url,
        "LLM_MODEL": model,
    }
    for field in ("sandbox_backend", "debug_max_rounds", "project_token_budget", "max_parallel_tasks",
                  "backend_split_tests"):
        if field in body.model_fields_set:
            updates[field.upper()] = str(getattr(body, field))
    if body.llm_api_key:
        updates["LLM_API_KEY"] = body.llm_api_key
    return _apply_updates(updates)


@router.delete("/config/api-key")
async def clear_model_key(expected_revision: str = Query(pattern=r"^[0-9a-f]{32}$")) -> dict[str, object]:
    _check_revision(expected_revision)
    return _apply_updates({"LLM_API_KEY": ""})


def _apply_updates(updates: dict[str, str]) -> dict[str, object]:
    # No await between checking the revision, swapping the file and
    # invalidating the caches in the single backend process.
    try:
        _write_env_updates(config_module.ENV_FILE, updates)
    except (OSError, UnicodeError):
        raise HTTPException(500, f"无法保存 {config_module.ENV_FILE.name}，请检查文件编码和目录写入权限") from None
    # 同步热更新环境变量覆盖（若启动进程时外部环境注入过同名变量）
    if not config_module.IN_COMPOSE:
        for name in list(os.environ):
            if name.upper() in updates:
                os.environ[name] = updates[name.upper()]

    get_settings.cache_clear()
    registry_module._registry = None
    return _public_config()


@router.post("/test-llm")
async def test_llm_connection(body: LLMTestRequest | None = None) -> dict[str, object]:
    settings = get_settings()
    body = body or LLMTestRequest()
    _check_revision(body.expected_revision)
    base_url = _validate_base_url(body.llm_base_url if body.llm_base_url is not None else settings.llm_base_url)
    model = _validate_model(body.llm_model if body.llm_model is not None else settings.llm_model)
    _require_key_for_new_endpoint(base_url, body.llm_api_key)
    api_key = body.llm_api_key or settings.llm_api_key.strip()

    if not api_key:
        raise HTTPException(422, "未配置 API Key，请先填写后再测试连通性")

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
            "model": (resp.model or model).replace(api_key, "***"),
            "latency_ms": latency_ms,
            "reply": (resp.text or "").strip().replace(api_key, "***")[:80],
        }
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        if isinstance(exc, ModelHTTPError):
            error = exc.public_message
        elif isinstance(exc, httpx.HTTPStatusError):
            error = f"模型接口返回 HTTP {exc.response.status_code}，请检查地址、模型和密钥"
        elif isinstance(exc, httpx.TimeoutException):
            error = "连接超时，请检查网络或稍后重试"
        elif isinstance(exc, httpx.TransportError):
            error = "无法连接模型服务，请检查网络和接口地址"
        else:
            error = "模型请求失败，请检查服务是否兼容 OpenAI 接口"
        return {
            "ok": False,
            "model": model.replace(api_key, "***"),
            "latency_ms": latency_ms,
            "error": error,
        }
    finally:
        await provider.close()

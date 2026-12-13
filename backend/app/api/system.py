"""系统状态与本地开发环境检查 API（不暴露任何明文密钥）。"""
from __future__ import annotations

import asyncio
import re
from contextlib import suppress
from shutil import which

import httpx
from fastapi import APIRouter

from app import __version__
from app.agents.registry import ModelConfigurationError, _validate_model_settings
from app.config import get_settings

router = APIRouter(prefix="/api/system", tags=["system"])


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

    github = await _check_github_cli()
    return {
        "version": __version__,
        "sandbox_backend": settings.sandbox_backend,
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

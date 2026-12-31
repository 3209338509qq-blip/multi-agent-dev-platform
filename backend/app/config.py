"""平台配置：环境变量集中管理（pydantic-settings）。

所有可调参数在此定义，.env 覆盖默认值（见 .env.example）。
"""
import os
from functools import cached_property, lru_cache
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/
DEFAULT_LLM_TIMEOUT_SECONDS = 200.0
IN_COMPOSE = os.getenv("MADP_COMPOSE") == "1"
ENV_FILE = BASE_DIR / "data" / "settings.env" if IN_COMPOSE else BASE_DIR.parent / ".env"
_EDITABLE_SETTINGS = {
    "llm_provider", "llm_base_url", "llm_api_key", "llm_model", "sandbox_backend",
    "debug_max_rounds", "project_token_budget", "max_parallel_tasks", "backend_split_tests",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR.parent / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---- LLM ----
    llm_provider: str = "openai_compatible"
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_max_tokens: int = 4096
    llm_temperature: float = 0.2
    llm_timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS
    llm_max_retries: int = 3
    backend_split_tests: bool = False

    # ---- 数据库 ----
    database_url: str = "sqlite+aiosqlite:///" + str(BASE_DIR / "data" / "platform.db")

    # ---- Redis / 事件总线 ----
    redis_url: str = ""

    # ---- 工作区与运行参数 ----
    workspace_root: str = str(BASE_DIR.parent / "workspace")
    sandbox_backend: str = "local"          # local | docker
    test_python: str | None = None
    agent_timeout_seconds: float = 1800.0
    task_max_retries: int = 2
    debug_max_rounds: int = 3
    project_token_budget: int = 600_000
    max_parallel_tasks: int = 2

    # ---- Web ----
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @cached_property
    def revision(self) -> str:
        # Deliberately independent of the secret. A save or restart replaces
        # the cached settings object and invalidates open settings dialogs.
        return uuid4().hex


@lru_cache
def get_settings() -> Settings:
    if os.environ.get("MADP_OFFLINE_DEMO") == "1":
        # The bundled demo has its own database, workspace and fixed agents.
        # Loading the regular .env can import credentials or break offline startup.
        return Settings(_env_file=None, llm_api_key="", redis_url="", sandbox_backend="local")
    if not IN_COMPOSE:
        return Settings(_env_file=str(ENV_FILE))

    # Compose injects bootstrap values as environment variables. Only settings
    # editable through the API may override those values after a recreation.
    saved = {
        key.lower(): value
        for key, value in dotenv_values(ENV_FILE, interpolate=False).items()
        if key.lower() in _EDITABLE_SETTINGS and value is not None
    }
    bootstrap = Settings(_env_file=None)
    if "llm_base_url" not in saved:
        # An explicit empty value disables a bootstrap key, even if no
        # endpoint override has ever been saved in the Compose volume.
        if saved.get("llm_api_key"):
            saved.pop("llm_api_key")
    elif saved["llm_base_url"].rstrip("/") != bootstrap.llm_base_url.strip().rstrip("/"):
        # A newly injected key must never follow a previous endpoint.
        saved.setdefault("llm_api_key", "")
    return Settings(_env_file=None, **saved)

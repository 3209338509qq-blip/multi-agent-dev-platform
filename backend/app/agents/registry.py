"""全局 Agent 注册表单例。

create_default_registry() 注册全部 8 个 Agent（使用配置的 LLM Provider）。
测试通过 set_registry() 注入 ScriptedAgent 覆盖。
"""
from __future__ import annotations
from app.orchestrator.orchestrator import AgentRegistry
from app.models import AgentRole

_registry: AgentRegistry | None = None


class ModelConfigurationError(ValueError):
    """The default model cannot be used with the current local settings."""


def _validate_model_settings(settings) -> None:
    import httpx

    if settings.llm_provider.strip() != "openai_compatible":
        raise ModelConfigurationError("当前仅支持 OpenAI 兼容模型。请设置 LLM_PROVIDER=openai_compatible。")
    if not settings.llm_api_key.strip():
        raise ModelConfigurationError("未配置模型密钥。请在工作台右上角设置密钥，或填写 .env 中的 LLM_API_KEY 后重启后端。")
    if not settings.llm_model.strip():
        raise ModelConfigurationError("未配置模型名称。请在工作台右上角设置模型，或填写 .env 中的 LLM_MODEL 后重启后端。")

    try:
        url = httpx.URL(settings.llm_base_url.strip())
    except httpx.InvalidURL:
        raise ModelConfigurationError("模型地址无效。请检查 .env 中的 LLM_BASE_URL。") from None
    if (url.scheme not in {"http", "https"} or not url.host or url.userinfo
            or url.query or url.fragment):
        raise ModelConfigurationError("模型地址无效。请检查 .env 中的 LLM_BASE_URL。")


def get_registry() -> AgentRegistry:
    global _registry
    if _registry is None:
        _registry = create_default_registry()
    return _registry


def set_registry(registry: AgentRegistry) -> None:
    global _registry
    _registry = registry


def create_default_registry() -> AgentRegistry:
    """创建包含全部 8 个 Agent 的注册表（使用配置的 LLM Provider）。"""
    from app.config import get_settings
    from app.llm.openai_compat import OpenAICompatProvider
    from app.agents.pm import PMAgent
    from app.agents.architect import ArchitectAgent
    from app.agents.backend import BackendAgent
    from app.agents.frontend import FrontendAgent
    from app.agents.test_agent import TestAgent
    from app.agents.review import ReviewAgent
    from app.agents.debug import DebugAgent
    from app.agents.git import GitAgent

    settings = get_settings()

    _validate_model_settings(settings)

    # 创建 LLM Provider
    llm = OpenAICompatProvider(
        base_url=settings.llm_base_url.strip(),
        api_key=settings.llm_api_key.strip(),
        model=settings.llm_model.strip(),
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )

    registry = AgentRegistry()
    registry.register(PMAgent(llm))
    registry.register(ArchitectAgent(llm))
    registry.register(BackendAgent(llm, split_tests=settings.backend_split_tests))
    registry.register(FrontendAgent(llm))
    registry.register(TestAgent(python=settings.test_python, sandbox_backend=settings.sandbox_backend))
    registry.register(ReviewAgent(llm))
    registry.register(DebugAgent(llm))
    registry.register(GitAgent())

    return registry

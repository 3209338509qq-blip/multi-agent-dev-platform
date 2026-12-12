"""OpenAI Compatible Provider (httpx direct).

Covers: DeepSeek / MiMo / Qwen / OpenAI / SiliconFlow /chat/completions.
"""
from __future__ import annotations
import json, logging, re, time
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying, stop_after_attempt, wait_exponential,
    retry_if_exception, before_sleep_log,
)

from app.llm import (
    ChatMessage, LLMProvider, LLMResponse, SchemaValidationError,
)

from app.llm.usage import check_budget, mark_permanent_failure, record_usage


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (408, 429) or exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


logger = logging.getLogger("madp.llm.openai_compat")
DEEPSEEK_JSON_RETRY_TOKEN_LIMIT = 32768


class OpenAICompatProvider(LLMProvider):
    def __init__(self, base_url: str, api_key: str, model: str = "deepseek-chat",
                 timeout: float = 120.0, max_retries: int = 3) -> None:
        self._base_url = base_url.rstrip("/")
        self._is_deepseek = httpx.URL(self._base_url).host == "api.deepseek.com"
        self._api_key = api_key
        self._model = model
        self._timeout = timeout
        self._max_retries = max_retries
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                timeout=httpx.Timeout(self._timeout),
            )
        return self._client

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def generate(self, messages: list[ChatMessage], *, model: str | None = None,
                       temperature: float | None = None, max_tokens: int | None = None,
                       timeout: float | None = None, json_output: bool = False) -> LLMResponse:
        client = await self._get_client()
        payload: dict[str, Any] = {
            "model": model or self._model,
            "messages": [m.to_openai() for m in messages],
            "temperature": temperature if temperature is not None else 0.2,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if json_output and self._is_deepseek:
            payload["response_format"] = {"type": "json_object"}
            payload["thinking"] = {"type": "disabled"}
        req_timeout = timeout or self._timeout
        t0 = time.monotonic()
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(1 + max(0, self._max_retries)),
            wait=wait_exponential(multiplier=1, min=2, max=30),
            before_sleep=before_sleep_log(logger, logging.WARNING),
            reraise=True,
        ):
            with attempt:
                check_budget()
                resp = await client.post("/chat/completions", json=payload, timeout=httpx.Timeout(req_timeout))
                if resp.status_code >= 400:
                    if resp.status_code < 500 and resp.status_code not in (408, 429):
                        mark_permanent_failure()
                    resp.raise_for_status()
        data = resp.json()
        choice = data["choices"][0]
        msg = choice["message"]
        usage = data.get("usage") or {}
        duration_ms = int((time.monotonic() - t0) * 1000)
        logger.info("LLM %s: %dms, prompt=%d, completion=%d", payload["model"], duration_ms, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
        # MiMo 等推理模型：thinking 在 reasoning_content，answer 在 content
        # 当 content 为空时保留空字符串（不 fallback 到 reasoning），由调用方决定
        response = LLMResponse(
            text=msg.get("content") or "", model=data.get("model", payload["model"]),
            prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0), finish_reason=choice.get("finish_reason"), raw=data,
        )

        record_usage(response)
        return response

    async def generate_json(self, messages: list[ChatMessage], schema: dict[str, Any], *,
                            model: str | None = None, temperature: float | None = None,
                            max_tokens: int | None = None, timeout: float | None = None) -> dict[str, Any]:
        schema_hint = json.dumps(schema, ensure_ascii=False, indent=2)
        enhanced = list(messages)
        instruction = "\n\nPlease output valid JSON matching this schema (nothing else):\n" + schema_hint
        if enhanced and enhanced[0].role == "system":
            enhanced[0] = ChatMessage(role="system", content=enhanced[0].content + instruction)
        else:
            enhanced.insert(0, ChatMessage(role="system", content=instruction.lstrip()))
        options = {
            "model": model,
            "temperature": temperature if temperature is not None else 0.1,
            "timeout": timeout,
        }
        if self._is_deepseek:
            options["json_output"] = True
            max_tokens = max_tokens or 8192
        resp = await self.generate(enhanced, max_tokens=max_tokens, **options)
        if self._is_deepseek and (resp.finish_reason == "length" or not resp.text.strip()):
            retry_tokens = max_tokens
            if resp.finish_reason == "length" and max_tokens < DEEPSEEK_JSON_RETRY_TOKEN_LIMIT:
                retry_tokens = min(max_tokens * 2, DEEPSEEK_JSON_RETRY_TOKEN_LIMIT)
            if resp.finish_reason != "length" or retry_tokens > max_tokens:
                resp = await self.generate(enhanced, max_tokens=retry_tokens, **options)
        if resp.finish_reason == "length":
            raise SchemaValidationError("模型输出达到 token 上限，JSON 被截断。请缩小本次需求范围后重试。")
        text = resp.text.strip()
        if not text:
            raise SchemaValidationError("模型返回了空的 JSON 内容。")
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
            text = text.strip()
        try:
            result = json.loads(text)
        except json.JSONDecodeError as e:
            raise SchemaValidationError(f"LLM output is not valid JSON: {e}") from None
        if not isinstance(result, dict):
            raise SchemaValidationError("模型返回的 JSON 必须是一个对象。")
        required = schema.get("required", [])
        if required:
            missing = [k for k in required if k not in result]
            if missing:
                raise SchemaValidationError(f"JSON missing required fields: {missing}")
        return result

    def count_tokens(self, text: str) -> int:
        """Crude token estimate (budget control, +/-20% tolerance)."""
        cn = len(re.findall(r"[\u4e00-\u9fff]", text))
        en = len(re.findall(r"[a-zA-Z]+", text))
        other = len(text) - cn - sum(len(w) for w in re.findall(r"[a-zA-Z]+", text))
        return int(cn * 1.5 + en * 1.3 + other * 0.5)

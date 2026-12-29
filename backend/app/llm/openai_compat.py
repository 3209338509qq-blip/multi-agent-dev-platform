"""OpenAI Compatible Provider (httpx direct).

Covers: DeepSeek / MiMo / Qwen / OpenAI / SiliconFlow /chat/completions.
"""
from __future__ import annotations
import json
import logging
import re
import time
from typing import Any, NoReturn

import httpx
from tenacity import (
    AsyncRetrying, stop_after_attempt, wait_exponential,
    retry_if_exception, before_sleep_log,
)

from app.config import DEFAULT_LLM_TIMEOUT_SECONDS
from app.llm import (
    ChatMessage, LLMProvider, LLMResponse, SchemaValidationError, require_json_fields,
)

from app.llm.usage import charge_estimate, check_budget, mark_permanent_failure, record_usage


class ModelHTTPError(httpx.HTTPStatusError):
    """Expose only a locally generated hint, even if the gateway echoed the request."""

    def __init__(self, response: httpx.Response, *, exhausted: bool) -> None:
        status = response.status_code
        self.permanent = exhausted or (status < 500 and status not in (408, 429))
        hint = {
            400: "请检查模型名称及请求参数",
            401: "请检查 API Key 或上游登录状态",
            403: "请检查模型访问权限",
            404: "请检查接口地址及模型名称",
            408: "模型请求超时，请稍后重试",
            413: "请求内容过大，请缩短输入或检查网关限制",
            429: "请求过于频繁，请稍后重试",
            502: "模型网关未收到有效响应，请检查上游服务。使用本地中转时，请确认客户端仍已登录",
            503: "模型服务暂不可用，请稍后重试",
            504: "模型网关等待上游响应超时，请检查服务状态和网关超时设置",
        }.get(status, "请检查接口地址或服务状态")
        if exhausted:
            hint = "模型服务额度不足，请检查余额及配额"
        self.public_message = f"模型接口返回 HTTP {status}，{hint}"
        super().__init__(self.public_message, request=response.request, response=response)


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, ModelHTTPError):
        return not exc.permanent
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (408, 429) or exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


logger = logging.getLogger("madp.llm.openai_compat")
DEEPSEEK_JSON_RETRY_TOKEN_LIMIT = 32768


def _reject(message: str) -> NoReturn:
    mark_permanent_failure()
    raise SchemaValidationError(message)


def _tokens(value: Any) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
        value = int(value)
    return value if type(value) is int and 0 <= value <= 2_147_483_647 else 0


def _read_response(resp: httpx.Response, requested_model: str, api_key: str) -> LLMResponse:
    """Account for each billed reply before inspecting choices or retrying."""
    try:
        data = resp.json()
    except (ValueError, RecursionError):
        data = None
    body = data if isinstance(data, dict) else {}
    usage = body.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    prompt = _tokens(usage.get("prompt_tokens", usage.get("input_tokens")))
    completion = _tokens(usage.get("completion_tokens", usage.get("output_tokens")))
    model = body.get("model")
    if (not isinstance(model, str) or not model.strip() or len(model) > 128
            or not model.isprintable() or (api_key and api_key in model)):
        model = requested_model[:128]
    response = LLMResponse(
        text="", model=model, prompt_tokens=prompt, completion_tokens=completion,
        total_tokens=max(_tokens(usage.get("total_tokens")), prompt + completion), raw=body,
    )
    status = resp.status_code
    if usage or 200 <= status < 300:
        record_usage(response)

    error = body.get("error")
    codes = [error.get("code"), error.get("type")] if isinstance(error, dict) else []
    exhausted = any(c in ("insufficient_quota", "insufficient_balance", "billing_hard_limit_reached")
                    for c in codes)
    if not 200 <= status < 300:
        failure = ModelHTTPError(resp, exhausted=exhausted)
        if failure.permanent:
            mark_permanent_failure()
        raise failure
    if not isinstance(data, dict):
        _reject("模型接口未返回 JSON 对象，请检查 Base URL 和 Chat Completions 兼容性。")
    if exhausted:
        _reject("模型服务额度不足，请检查余额及配额。")
    if error:
        if any(c in ("rate_limit_exceeded", "server_error", "overloaded_error") for c in codes):
            raise SchemaValidationError("模型服务繁忙，请稍后重试。")
        _reject("模型接口返回错误，请检查密钥、模型名称和请求参数。")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        _reject("模型响应缺少有效的 choices，请检查 Chat Completions 兼容性。")
    choice = choices[0]
    reason = choice.get("finish_reason")
    if reason in ("content_filter", "safety", "refusal"):
        _reject("模型拒绝生成或触发内容过滤，请检查需求。")
    if reason in ("tool_calls", "function_call"):
        _reject("模型要求工具调用，请改用支持直接文本输出的模型。")
    response.finish_reason = "length" if reason == "max_tokens" else reason
    message = choice.get("message")
    if not isinstance(message, dict):
        _reject("模型响应缺少有效的 choices[0].message，请检查接口格式。")
    if message.get("tool_calls") or message.get("function_call"):
        _reject("模型要求工具调用，请改用支持直接文本输出的模型。")
    if message.get("refusal"):
        _reject("模型拒绝生成，请检查需求。")
    if "content" not in message and not message.get("reasoning_content") and response.finish_reason != "length":
        _reject("模型响应缺少 choices[0].message.content，请检查接口格式。")
    content = message.get("content")
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "refusal":
                _reject("模型拒绝生成，请检查需求。")
            if isinstance(block, dict) and block.get("type") in ("text", "output_text"):
                if not isinstance(block.get("text"), str):
                    _reject("模型响应中的文本块缺少有效的 text 字段。")
                parts.append(block["text"])
        content = "".join(parts)
    if content is not None and not isinstance(content, str):
        _reject("模型响应的 content 应为文本或文本块列表。")
    # Never promote private reasoning to answer text.
    response.text = content or ""
    return response


class OpenAICompatProvider(LLMProvider):
    def __init__(self, base_url: str, api_key: str, model: str = "deepseek-chat",
                 timeout: float = DEFAULT_LLM_TIMEOUT_SECONDS, max_retries: int = 3) -> None:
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
        # Long reviews need a generous read timeout but should not extend the
        # wait for an unreachable model server.
        seconds = self._timeout if timeout is None else timeout
        req_timeout = httpx.Timeout(seconds, connect=min(15.0, seconds))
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
                try:
                    resp = await client.post("/chat/completions", json=payload, timeout=req_timeout)
                except httpx.TimeoutException:
                    raise httpx.TimeoutException("模型请求超时，请稍后重试。") from None
                except httpx.TransportError:
                    raise httpx.TransportError("模型请求失败，请检查网络和接口地址。") from None
                response = _read_response(resp, payload["model"], self._api_key)
        if response.total_tokens == 0:
            # Some text gateways omit usage entirely. Keep provider totals untouched.
            estimate = sum(4 + self.count_tokens(m.content) for m in messages)
            charge_estimate(max(1, estimate + self.count_tokens(response.text)))
        duration_ms = int((time.monotonic() - t0) * 1000)
        logger.info("LLM: %dms, prompt=%d, completion=%d", duration_ms,
                    response.prompt_tokens, response.completion_tokens)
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
            _reject("模型输出达到 token 上限，JSON 被截断。请缩小本次需求范围后重试。")
        text = resp.text.strip()
        if not text:
            _reject("模型未返回可解析的正文，请检查模型是否支持 JSON 输出。")
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        # Some text bridges remove only the opening fence. Strip at most
        # one trailing fence, never search for JSON inside a longer response.
        text = text.removesuffix("```").strip()
        if not text:
            raise SchemaValidationError("模型未返回可解析的正文，代码块中没有 JSON 内容。")
        try:
            result = json.loads(text)
        except json.JSONDecodeError as e:
            if e.pos == len(text) or e.msg.startswith("Unterminated string"):
                raise SchemaValidationError(
                    f"模型返回的 JSON 未闭合（第 {e.lineno} 行，第 {e.colno} 列）。请检查输出长度限制或精简生成内容。"
                ) from None
            if e.pos == 0 and text[0] not in "{[":
                # An upstream gateway can return a successful status with a
                # short plain-text notice. Diagnose it without echoing content.
                if len(text) <= 120 and re.search(
                    r"(?:稍后(?:再试|重试)|\btry again later)[。.!！…\s]*$", text, re.IGNORECASE,
                ):
                    raise SchemaValidationError(
                        f"模型服务返回了稍后重试的提示（正文共 {len(text)} 个字符），未收到 JSON。"
                        "请检查上游服务状态和请求耗时。"
                    ) from None
                raise SchemaValidationError(
                    f"模型输出不是有效 JSON（正文共 {len(text)} 个字符，开头未识别到 JSON）。"
                    "请检查模型或网关是否支持直接返回 JSON 对象。"
                ) from None
            raise SchemaValidationError(f"模型输出不是有效 JSON（第 {e.lineno} 行，第 {e.colno} 列）。") from None
        except (ValueError, RecursionError):
            raise SchemaValidationError("模型输出的 JSON 数值或嵌套层级超出解析限制。") from None
        return require_json_fields(result, schema)


    def count_tokens(self, text: str) -> int:
        """Local heuristic for budget control, not a provider tokenizer."""
        cn = len(re.findall(r"[\u4e00-\u9fff]", text))
        words = re.findall(r"[a-zA-Z]+", text)
        other = len(text) - cn - sum(map(len, words))
        return int(cn * 1.5 + sum(max(1.3, len(w) / 4) for w in words) + other * 0.5 + 0.5)

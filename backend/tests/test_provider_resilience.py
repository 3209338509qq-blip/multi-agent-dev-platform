"""Synthetic gateway responses, never a real model request."""
from contextlib import asynccontextmanager

import httpx
import pytest
from tenacity import wait_none

from app.llm import SchemaValidationError
from app.llm.openai_compat import OpenAICompatProvider
from app.llm.usage import RunBudget, track_usage

SECRET = "sensitive-gateway-content"


@asynccontextmanager
async def gateway(*replies, limit=100, url="https://fixture.invalid/v1"):
    pending = iter(replies)
    calls = []

    def respond(request):
        calls.append(request)
        reply = next(pending)
        if isinstance(reply, Exception):
            raise reply
        return reply

    provider = OpenAICompatProvider(url, SECRET, "fixture", max_retries=1)
    async with httpx.AsyncClient(base_url=url, transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        with track_usage(RunBudget(limit)) as meter:
            yield provider, meter, calls


def reply(message, reason="stop", **extra):
    return httpx.Response(200, json={
        "choices": [{"message": message, "finish_reason": reason}], **extra,
    })


async def test_segmented_text_ignores_reasoning_and_handles_usage_aliases():
    blocks = [
        {"type": "reasoning", "text": SECRET},
        {"type": "text", "text": '```JSON\n{"name":'},
        {"type": "output_text", "text": '"你好"}\n```'},
    ]
    response = reply({"content": blocks}, usage={"input_tokens": "9", "output_tokens": 3})
    async with gateway(response) as (provider, meter, calls):
        assert await provider.generate_json([], {"required": ["name"]}) == {"name": "你好"}
        assert (meter.prompt_tokens, meter.completion_tokens, meter.total_tokens) == (9, 3, 12)
        assert len(calls) == 1


@pytest.mark.parametrize("response, expected", [
    (httpx.Response(200, text=SECRET), "JSON 对象"),
    (httpx.Response(200, json=[]), "JSON 对象"),
    (httpx.Response(200, json={"choices": []}), "choices"),
    (httpx.Response(200, json={"choices": [{}]}), "message"),
    (httpx.Response(200, json={"error": {"message": SECRET}}), "接口返回错误"),
    (reply({}), "message.content"),
    (reply({"tool_calls": [{}]}), "工具调用"),
    (reply({"content": None, "reasoning_content": SECRET}), "正文"),
    (reply({"content": [{"type": "text", "text": 1}]}), "文本块"),
    (reply({"content": {"text": SECRET}}), "文本块"),
    (reply({"content": "{}", "refusal": SECRET}), "拒绝"),
    (reply({"content": [{"type": "refusal", "refusal": SECRET}]}), "拒绝"),
    (reply({"content": SECRET}, "content_filter"), "过滤"),
    (reply({"content": SECRET}, "tool_calls"), "工具调用"),
    (reply({"content": "{}"}, "max_tokens"), "截断"),
])
async def test_structural_errors_are_actionable_and_do_not_echo_body(response, expected):
    async with gateway(response) as (provider, meter, calls):
        with pytest.raises(SchemaValidationError, match=expected) as exc:
            await provider.generate_json([], {})
        assert SECRET not in str(exc.value)
        assert meter.permanent_failure
        assert len(calls) == 1


async def test_usage_survives_malformed_choices_and_invalid_breakdown():
    response = httpx.Response(200, json={
        "choices": [], "usage": {"total_tokens": "37", "prompt_tokens": True, "completion_tokens": []},
    })
    async with gateway(response) as (provider, meter, _):
        with pytest.raises(SchemaValidationError):
            await provider.generate([])
        assert (meter.prompt_tokens, meter.completion_tokens) == (0, 0)
        assert meter.total_tokens == meter.budget.used == 37


async def test_refusal_consumes_usage_and_does_not_trigger_deepseek_empty_retry():
    response = reply({"refusal": SECRET}, usage={"prompt_tokens": 8, "completion_tokens": 1})
    async with gateway(response, url="https://api.deepseek.com") as (provider, meter, calls):
        with pytest.raises(SchemaValidationError, match="拒绝"):
            await provider.generate_json([], {})
        assert meter.total_tokens == meter.budget.used == 9
        assert len(calls) == 1


async def test_exhausted_credit_is_not_a_transient_rate_limit():
    response = httpx.Response(429, json={"error": {"code": "insufficient_quota", "message": SECRET}})
    async with gateway(response) as (provider, meter, calls):
        with pytest.raises(httpx.HTTPStatusError, match="额度不足") as exc:
            await provider.generate([])
        assert SECRET not in str(exc.value)
        assert meter.permanent_failure and len(calls) == 1


async def test_transient_retries_honor_consumed_budget(monkeypatch, caplog):
    monkeypatch.setattr("app.llm.openai_compat.wait_exponential", lambda **kw: wait_none())
    response = httpx.Response(503, json={"usage": {"total_tokens": 7}, "error": {"message": SECRET}})
    async with gateway(response, limit=7) as (provider, meter, calls):
        with pytest.raises(RuntimeError, match="7/7"):
            await provider.generate([])
        assert meter.permanent_failure and len(calls) == 1
        assert SECRET not in caplog.text


async def test_transport_exception_text_not_exposed_in_retry_logs(monkeypatch, caplog):
    monkeypatch.setattr("app.llm.openai_compat.wait_exponential", lambda **kw: wait_none())
    async with gateway(httpx.ReadTimeout(SECRET), httpx.ConnectError(SECRET)) as (provider, meter, calls):
        with pytest.raises(httpx.TransportError) as exc:
            await provider.generate([])
        assert len(calls) == 2 and not meter.permanent_failure
        assert SECRET not in str(exc.value) and SECRET not in caplog.text


async def test_missing_usage_charges_budget_without_inventing_billed_tokens():
    from app.llm import ChatMessage

    async with gateway(reply({"content": "2"}), limit=1) as (provider, meter, calls):
        messages = [ChatMessage(role="user", content="1+1")]
        resp = await provider.generate(messages)
        assert resp.text == "2" and resp.total_tokens == meter.total_tokens == 0
        assert meter.budget.used == meter.budget.estimated > 0
        with pytest.raises(RuntimeError, match="预算"):
            await provider.generate(messages)
        assert len(calls) == 1

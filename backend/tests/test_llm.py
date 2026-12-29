"""LLM Provider 测试：FakeProvider 单测 + OpenAICompatProvider mock 测试 + 真机 smoke test.

真实模型冒烟测试需要显式启用并注入临时环境变量。
"""
import json
import os
import pytest

from app.llm import ChatMessage, LLMResponse, SchemaValidationError
from app.llm.fake import FakeProvider


# ---------- FakeProvider 测试 ----------

class TestFakeProvider:
    @pytest.mark.asyncio
    async def test_generate_default(self):
        p = FakeProvider()
        resp = await p.generate([ChatMessage(role="user", content="hello")])
        assert resp.text == '{"result": "ok"}'
        assert resp.model == "fake-model"
        assert resp.prompt_tokens == 50
        assert p.call_count == 1

    @pytest.mark.asyncio
    async def test_generate_custom_script(self):
        p = FakeProvider(script={"text": "custom response", "prompt_tokens": 10})
        resp = await p.generate([ChatMessage(role="user", content="test")])
        assert resp.text == "custom response"
        assert resp.prompt_tokens == 10

    @pytest.mark.asyncio
    async def test_generate_json_valid(self):
        p = FakeProvider(script={"text": '{"name": "test", "value": 42}'})
        result = await p.generate_json(
            [ChatMessage(role="user", content="test")],
            schema={"type": "object", "required": ["name", "value"]},
        )
        assert result["name"] == "test"
        assert result["value"] == 42

    @pytest.mark.asyncio
    async def test_generate_json_missing_required(self):
        p = FakeProvider(script={"text": '{"name": "test"}'})
        with pytest.raises(SchemaValidationError, match="missing required fields"):
            await p.generate_json(
                [ChatMessage(role="user", content="test")],
                schema={"type": "object", "required": ["name", "value"]},
            )

    @pytest.mark.asyncio
    async def test_generate_json_invalid_json(self):
        p = FakeProvider(script={"text": "not json"})
        with pytest.raises(SchemaValidationError, match="not valid JSON"):
            await p.generate_json(
                [ChatMessage(role="user", content="test")],
                schema={"type": "object"},
            )

    def test_count_tokens(self):
        p = FakeProvider()
        assert p.count_tokens("hello world") == 2
        assert p.count_tokens("hello   world   test") == 3


# ---------- OpenAICompatProvider mock 测试 ----------

import httpx
from unittest.mock import AsyncMock, MagicMock, patch
from app.llm.openai_compat import OpenAICompatProvider


@pytest.mark.parametrize("timeout, read, connect", [(None, 200.0, 15.0), (3.0, 3.0, 3.0), (240.0, 240.0, 15.0)])
async def test_review_timeout_does_not_delay_connection_failure(timeout, read, connect):
    def respond(request):
        assert request.extensions["timeout"]["read"] == read
        assert request.extensions["timeout"]["connect"] == connect
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    provider = OpenAICompatProvider("https://test.invalid", "test")
    async with httpx.AsyncClient(base_url="https://test.invalid", transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        await provider.generate([ChatMessage(role="user", content="test")], timeout=timeout)


class TestOpenAICompatProvider:
    @pytest.mark.asyncio
    async def test_generate_success(self):
        """Mock httpx client to verify request construction."""
        provider = OpenAICompatProvider(
            base_url="https://test.api.com/v1",
            api_key="test-key",
            model="test-model",
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": "Hello from LLM"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "model": "test-model",
        }
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=mock_resp)
        mock_client.is_closed = False
        provider._client = mock_client

        resp = await provider.generate([ChatMessage(role="user", content="hello")])
        assert resp.text == "Hello from LLM"
        assert resp.prompt_tokens == 10
        assert resp.completion_tokens == 5
        mock_client.post.assert_called_once()
        call_args = mock_client.post.call_args
        assert call_args[0][0] == "/chat/completions"
        assert call_args[1]["json"]["model"] == "test-model"
        await provider.close()

    def test_count_tokens_chinese(self):
        provider = OpenAICompatProvider(base_url="https://test", api_key="k")
        count = provider.count_tokens("你好世界")
        assert count > 0
        assert count == 6  # 4 chars * 1.5

    def test_count_tokens_english(self):
        provider = OpenAICompatProvider(base_url="https://test", api_key="k")
        count = provider.count_tokens("hello world test")
        assert count > 0


@pytest.mark.parametrize(("first_content", "finish_reason", "retry_budget"), [
    ('{"architecture_doc": "unfinished', "length", 16000),
    ("  ", "stop", 8000),
])
async def test_deepseek_retries_incomplete_json(first_content, finish_reason, retry_budget):
    requests = []

    def respond(request):
        assert request.url.path == "/chat/completions"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            content, reason = first_content, finish_reason
        else:
            content, reason = '{"architecture_doc": "设计完成"}', "stop"
        return httpx.Response(200, json={"choices": [
            {"message": {"content": content}, "finish_reason": reason},
        ]})

    provider = OpenAICompatProvider("https://api.deepseek.com", "fixture", "deepseek-flash")
    async with httpx.AsyncClient(base_url="https://api.deepseek.com", transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        result = await provider.generate_json(
            [ChatMessage(role="user", content="生成设计")],
            schema={"type": "object", "required": ["architecture_doc"]},
            max_tokens=8000,
        )
    assert result == {"architecture_doc": "设计完成"}
    assert [payload["max_tokens"] for payload in requests] == [8000, retry_budget]
    for payload in requests:
        assert payload["response_format"] == {"type": "json_object"}
        assert payload["thinking"] == {"type": "disabled"}
        assert "JSON" in payload["messages"][0]["content"]


async def test_deepseek_stops_retrying_at_token_cap():
    limits = []

    def respond(request):
        limits.append(json.loads(request.content)["max_tokens"])
        return httpx.Response(200, json={"choices": [
            {"message": {"content": '{"draft": "unfinished'}, "finish_reason": "length"},
        ]})

    provider = OpenAICompatProvider("https://api.deepseek.com", "fixture", "deepseek-flash")
    async with httpx.AsyncClient(base_url="https://api.deepseek.com", transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        with pytest.raises(SchemaValidationError, match="JSON 被截断"):
            await provider.generate_json([ChatMessage(role="user", content="test")], schema={}, max_tokens=24000)
    assert limits == [24000, 32768]


@pytest.mark.parametrize(("content", "reason"), [
    ('{"files":[{"content":"private source"}]', "JSON 未闭合"),
    ('{"files":[{"content":"private source', "JSON 未闭合"),
    ('{"files":,"private source"}', "不是有效 JSON"),
    ('{"files":[]} extra ```', "不是有效 JSON"),
    ('{"files":[]}{"files":[]}```', "不是有效 JSON"),
    ('{"files":[```', "未闭合"),
    ("  private source   ", "正文共 14 个字符"),
    ("服务繁忙，请稍后再试。", "模型服务返回了稍后重试的提示"),
    ("private source，请稍后重试！", "模型服务返回了稍后重试的提示"),
    ("private source. Please try again later.", "模型服务返回了稍后重试的提示"),
    ("private source，请稍后再试的示例文案", "开头未识别到 JSON"),
    ("private source" * 10 + "稍后再试", "开头未识别到 JSON"),
    ("```json\n  \n```", "代码块中没有 JSON"),
])
async def test_unusable_completions_are_rejected_without_echoing_source(content, reason):
    def respond(request):
        return httpx.Response(200, json={"choices": [
            {"message": {"content": content}, "finish_reason": "stop"},
        ]})

    url = "https://compatible.example/v1"
    provider = OpenAICompatProvider(url, "fixture", "test-model")
    async with httpx.AsyncClient(base_url=url, transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        with pytest.raises(SchemaValidationError, match=reason) as failure:
            await provider.generate_json([ChatMessage(role="user", content="test")], schema={"required": ["files"]})
        assert "private source" not in str(failure.value)


async def test_retry_notice_does_not_cause_a_hidden_call_or_change_json_data():
    messages = ["服务忙，请稍后再试", '{"result": "服务忙，请稍后再试"}']
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [
            {"message": {"content": messages[len(calls) - 1]}, "finish_reason": "stop"},
        ]})

    url = "https://compatible.example/v1"
    provider = OpenAICompatProvider(url, "fixture", "test-model")
    async with httpx.AsyncClient(base_url=url, transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        with pytest.raises(SchemaValidationError, match="上游服务状态"):
            await provider.generate_json([], schema={})
        assert len(calls) == 1
        assert await provider.generate_json([], schema={}) == {"result": messages[0]}
        assert len(calls) == 2


@pytest.mark.parametrize("opening,closing", [
    ("", ""), ("```json\n", "\n```"), ("", "```"), ("```JSON\n", ""),
])
async def test_other_compatible_endpoints_keep_existing_json_request(opening, closing):
    def respond(request):
        payload = json.loads(request.content)
        assert "response_format" not in payload
        assert "thinking" not in payload
        return httpx.Response(200, json={"choices": [
            {"message": {"content": opening + '{"result": true, "code": "```"}' + closing}, "finish_reason": "stop"},
        ]})

    base_url = "https://compatible.example/v1"
    provider = OpenAICompatProvider(base_url, "fixture", "test-model")
    async with httpx.AsyncClient(base_url=base_url, transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        assert await provider.generate_json(
            [ChatMessage(role="user", content="test")], schema={"required": ["result"]},
        ) == {"result": True, "code": "```"}


# ---------- 真机 smoke test（MiMo） ----------

@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("MADP_REAL_MODEL_SMOKE") != "1", reason="真实模型冒烟测试默认关闭")
async def test_mimo_smoke():
    """仅通过显式环境变量接收临时凭据。"""
    base_url = os.environ.get("MADP_SMOKE_BASE_URL")
    api_key = os.environ.get("MADP_SMOKE_API_KEY")
    model = os.environ.get("MADP_SMOKE_MODEL")
    if not all([base_url, api_key, model]):
        pytest.fail("已启用真实测试，请设置 MADP_SMOKE_BASE_URL、MADP_SMOKE_API_KEY 和 MADP_SMOKE_MODEL")

    from app.llm.usage import RunBudget, track_usage
    provider = OpenAICompatProvider(base_url=base_url, api_key=api_key, model=model, timeout=120.0, max_retries=0)
    try:
        with track_usage(RunBudget(0)) as meter:
            resp = await provider.generate(
                messages=[ChatMessage(role="user", content="请计算 1+1，只回复结果对应的阿拉伯数字。")],
                max_tokens=512,
            )
            assert resp.text.strip().rstrip("。.") == "2", "模型必须返回正确的可见答案"
            assert resp.model and provider.count_tokens(resp.text) > 0
            assert meter.calls == 1
            if "usage" in (resp.raw or {}) or os.getenv("MADP_SMOKE_ALLOW_ESTIMATE") != "1":
                assert resp.total_tokens > 0, "未获得有效服务商用量，纯文本桥接可显式启用估算验收"
                assert meter.budget.used == resp.total_tokens == meter.total_tokens
                assert not meter.budget.estimated
            else:
                assert meter.total_tokens == 0 and meter.budget.used == meter.budget.estimated > 0
            reported_before_json = meter.total_tokens
            result = await provider.generate_json(
                [ChatMessage(role="user", content='仅返回 JSON 对象，answer 字段是 17 加 25 的整数结果。')],
                schema={"type": "object", "required": ["answer"], "properties": {"answer": {"type": "integer"}}},
                max_tokens=1024,
            )
            assert type(result["answer"]) is int and result["answer"] == 42
            assert meter.calls == 2 and meter.budget.used == meter.total_tokens + meter.budget.estimated
            if os.getenv("MADP_SMOKE_ALLOW_ESTIMATE") != "1":
                assert meter.total_tokens > reported_before_json and meter.budget.estimated == 0
            print(f"model={resp.model} calls={meter.calls} reported={meter.total_tokens} estimated={meter.budget.estimated}")
    finally:
        await provider.close()


@pytest.mark.parametrize("status,retries,expected", [(401, 3, 1), (429, 0, 1), (503, 1, 2)])
async def test_http_retry_policy(status, retries, expected, monkeypatch):
    from tenacity import wait_none
    from app.llm.usage import RunBudget, track_usage
    monkeypatch.setattr("app.llm.openai_compat.wait_exponential", lambda **kw: wait_none())
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status)

    provider = OpenAICompatProvider("https://example.test", "test", max_retries=retries)
    async with httpx.AsyncClient(base_url="https://example.test", transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        with track_usage(RunBudget(100)) as usage, pytest.raises(httpx.HTTPStatusError):
            await provider.generate([])
    assert len(requests) == expected
    assert usage.permanent_failure == (status == 401)


async def test_usage_counts_truncated_response_and_accepts_null_usage():
    from app.llm.usage import RunBudget, track_usage
    responses = iter([
        {"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
         "usage": {"prompt_tokens": 12, "completion_tokens": 4}},
        {"choices": [{"message": {"content": "{}"}}], "usage": None},
    ])
    url = "https://api.deepseek.com"
    provider = OpenAICompatProvider(url, "test")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=next(responses)))
    async with httpx.AsyncClient(base_url=url, transport=transport) as client:
        provider._client = client
        with track_usage(RunBudget(100)) as usage:
            assert await provider.generate_json([], {}) == {}
    assert usage.calls == 2 and usage.total_tokens == 16
    assert usage.budget.estimated > 0
    assert usage.estimated_tokens == usage.budget.estimated
    assert usage.budget.used == 16 + usage.budget.estimated

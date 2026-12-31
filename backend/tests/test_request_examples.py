"""A typed JSON example must survive architecture planning without preserving example values in metadata."""
import json
from pathlib import Path

import pytest

from app.agents import AgentContext
from app.agents.architect import ArchitectAgent
from app.agents.request_examples import bind_examples, request_examples
from app.llm.fake import FakeProvider
from app.models import AgentRole, TaskStatus


BATCH = 'POST /api/items 批量登记。请求体示例 {"ref":"TEST","rows":[{"name":"Alice"}],"n":2,"confirm":false}。'
TYPES = {"ref": "string", "rows": "object[]", "n": "integer", "confirm": "boolean"}


def test_extract_only_a_labelled_local_request_without_literal_sample_values():
    assert request_examples(BATCH) == {"POST /api/items": TYPES}
    assert not request_examples(BATCH.replace("请求体示例", "表单示例"))
    assert not request_examples(BATCH.replace("请求体示例", "响应示例"))
    assert not request_examples(BATCH.replace("/api/items", "https://example.org/api/items"))
    assert not request_examples(BATCH.replace("请求体示例", "GET /api/other 请求体示例"))
    assert not request_examples(BATCH.replace('{"ref"', '[{"ref"'))
    assert not request_examples(BATCH.replace('{"ref"', '[' * 1500 + '{"ref"'))
    sample = 'patch /api/data/{id} 请求体示例：{"labels":["one","two"],"config":{},"unknown":null}'
    assert request_examples(sample) == {"PATCH /api/data/{id}": {"labels": "string[]", "config": "object"}}


def test_skip_disputed_fields_and_never_trust_generated_metadata():
    examples = request_examples(BATCH + '\n' + BATCH.replace('[{"name":"Alice"}]', '"a,b"'))
    assert "rows" not in examples["POST /api/items"]
    designs = [{"path": "/api/wrong", "method": "POST", "request_example_types": TYPES}, None]
    assert not bind_examples(designs, examples)
    assert "request_example_types" not in designs[0]


@pytest.mark.parametrize("body", [
    '{"rows":"a,b","rows":[]}', '{"rows":[{"id":1,"id":2}]}', '{"rows":[NaN]}', '{"rows":Infinity}',
])
def test_ambiguous_or_invalid_json_is_not_a_contract(body):
    assert not request_examples("POST /api/items 请求体示例 " + body)


@pytest.mark.parametrize("other", ["{}", '{"rows":null}'])
def test_empty_or_null_example_does_not_confirm_a_required_array(other):
    extra = "POST /api/items 请求体示例 " + other
    for lines in ([extra, BATCH], [BATCH, extra, BATCH]):
        assert not request_examples("\n".join(lines))


@pytest.mark.parametrize("request_text", ["rows: string", "rows（字符串）", "rows(str)",
    "rows(1-4 段首尾相接的字符串，英文分号分段)", {"rows": "string"}, {"rows": {"type": "string"}},
    {"type": "object", "properties": {"rows": {"type": "string"}}},
    '{"type":"object","properties":{"rows":{"type":"string"}}}', "{rows: STRING, ref: string}"])
async def test_refuse_explicit_array_to_string_conflicts_before_writing_architecture(request_text, tmp_path):
    output = dict(tech_stack={}, api_design=[dict(method="POST", path="/api/items", request=request_text)],
                  database_schema=[], architecture_doc="incompatible")
    provider = FakeProvider({"text": json.dumps(output)})
    ctx = AgentContext("a", "p", AgentRole.ARCHITECT, "架构", BATCH, workspace_path=str(tmp_path))
    result = await ArchitectAgent(provider).run(ctx)
    assert result.status == TaskStatus.FAILED and result.output_data == {"retry_fields": ["api_design"]}
    assert "rows" in result.error and "JSON 数组" in result.error
    assert not (tmp_path / "architecture.md").exists()
    assert "object[]" in provider.last_messages[-1].content


@pytest.mark.parametrize("description", [
    "rows: string[]", "rows: object[]", "rows: 字符串数组", "rows: 不接受字符串", "all_rows: string",
    {"rows": {"type": "array"}}, None,
    '{"rows":[{"rows":"string"}]}', '{"meta":{"rows":"string"},"rows":"array"}',
    '{"rows":"string","rows":"array"}',
    {"type": "object", "properties": {"rows": {"type": ["string", "array"]}}},
    "rows(1-4 段，不允许传入的字符串)", "rows(1-4 段不可使用的字符串)", "ROWS: string",
])
def test_do_not_guess_ambiguous_types(description):
    row = dict(method="post", path="/api/items", request=description)
    assert not bind_examples([row], request_examples(BATCH))
    assert row["request_example_types"] == TYPES


async def test_dispatch_uses_an_object_array_even_though_the_ui_takes_separated_text(tmp_path):
    path = Path(__file__).resolve().parents[2] / "frontend/src/templates/dispatch.json"
    text = "\n".join(json.loads(path.read_text())["requirement"])
    request = dict(method="POST", path="/api/orders", request="legs: object[]", request_example_types={"fake": "str"})
    output = dict(tech_stack={}, api_design=[request], database_schema=[], architecture_doc="冷链联运")
    ctx = AgentContext("a", "p", AgentRole.ARCHITECT, "架构", text, workspace_path=str(tmp_path))
    result = await ArchitectAgent(FakeProvider({"text": json.dumps(output)})).run(ctx)
    assert result.status == TaskStatus.SUCCESS
    assert result.output_data["api_design"][0]["request_example_types"] == {
        "ref": "string", "dry": "integer", "cold": "integer", "legs": "object[]"}
    assert (tmp_path / "architecture.md").read_text() == "冷链联运"

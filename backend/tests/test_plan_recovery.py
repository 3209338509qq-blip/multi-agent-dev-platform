"""A parseable model response still has to survive storage and the workbench JSON API."""
from copy import deepcopy
import json

import httpx
import pytest
from sqlalchemy import select

import app.database as db_mod
from app.agents import AgentContext, ScriptedAgent
from app.agents.pm import PMAgent
from app.llm.fake import FakeProvider
from app.llm.openai_compat import OpenAICompatProvider
from app.models import AgentRole, AgentRun, ProjectStatus, RunStatus, Task, TaskStatus
from app.orchestrator import AgentRegistry, Orchestrator
from app.services.event_bus import EventBus
from app.services.memory import MemoryService
from test_pm_agent import PM_OUTPUT, _create_project_with_pm, setup_env


async def run_plan(plan):
    provider = FakeProvider({"text": json.dumps(plan)})
    return await PMAgent(provider).run(AgentContext("t", "p", AgentRole.PM, "需求", "剧场改签"))


@pytest.mark.parametrize("path", [
    ("project_name",), ("description",), ("requirements", 0, "description"),
    ("acceptance_criteria", 0), ("tasks", 0, "title"), ("tasks", 1, "description"),
])
async def test_pm_rejects_lone_surrogates_before_publishing_success(path):
    plan = deepcopy(PM_OUTPUT)
    node = plan
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = "rejected-content\ud83d"
    result = await run_plan(plan)
    assert result.status == TaskStatus.FAILED and result.retryable
    assert result.output_data == {"retry_fields": []}
    assert result.error and "rejected-content" not in result.error
    result.error.encode("utf-8")


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
async def test_pm_rejects_nonfinite_numbers_in_nested_metadata(value):
    result = await run_plan({**PM_OUTPUT, "metadata": {"estimate": [value]}})
    assert result.status == TaskStatus.FAILED and result.retryable
    assert result.output_data == {"retry_fields": []}


@pytest.mark.parametrize("field", ["requirements", "acceptance_criteria"])
@pytest.mark.parametrize("bad", [None, " ", {}, False, []])
async def test_pm_rejects_empty_plan_items_even_after_valid_ones(field, bad):
    result = await run_plan({**PM_OUTPUT, field: [*PM_OUTPUT[field], bad]})
    assert result.status == TaskStatus.FAILED
    assert result.output_data == {"retry_fields": [field]}


async def test_legacy_plan_items_and_valid_unicode_still_work():
    requirements = ["换座 🎟️", {"id": "FR-1"}, {"description": "退票"}]
    result = await run_plan({**PM_OUTPUT, "requirements": requirements})
    assert result.status == TaskStatus.SUCCESS
    assert result.output_data["requirements"] == requirements


async def test_recovery_preserves_the_brief_and_counts_every_response_once(setup_env):
    pid = await _create_project_with_pm(setup_env["tmp_path"], setup_env["ws_root"])
    async with db_mod.async_session_factory() as db:
        task = await db.scalar(select(Task).where(Task.project_id == pid))
        task.max_retries = 2
        await db.commit()
    requests = []
    replies = iter([
        '{"project_name" "rejected-content"}',
        json.dumps({**PM_OUTPUT, "description": "rejected-content\ud83d"}),
        json.dumps(PM_OUTPUT),
    ])

    def respond(request):
        requests.append(json.loads(request.content)["messages"][-1]["content"])
        return httpx.Response(200, json={
            "choices": [{"message": {"content": next(replies)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        })

    provider = OpenAICompatProvider("https://test.invalid", "offline")
    bus = EventBus()
    registry = AgentRegistry()
    registry.register(PMAgent(provider))
    for definition in PM_OUTPUT["tasks"]:
        registry.register(ScriptedAgent(AgentRole(definition["role"])))
    async with httpx.AsyncClient(base_url="https://test.invalid", transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        orch = Orchestrator(pid, registry, bus, MemoryService(setup_env["ws_root"]), setup_env["settings"])
        assert await orch.run() == ProjectStatus.COMPLETED

    assert len(requests) == 3
    assert all("班费管理系统" in prompt and "rejected-content" not in prompt for prompt in requests)
    assert all("上次输出" in prompt for prompt in requests[1:])
    events = bus.get_project_events(pid)
    assert [e.payload["retry_count"] for e in events if e.type == "task_retrying"] == [1, 2]
    assert sum(e.type == "project_started" for e in events) == 1
    assert "rejected-content" not in json.dumps([e.to_dict() for e in events])
    async with db_mod.async_session_factory() as db:
        attempts = list(await db.scalars(select(AgentRun).where(
            AgentRun.project_id == pid, AgentRun.agent_role == AgentRole.PM,
        ).order_by(AgentRun.started_at)))
        assert [a.status for a in attempts] == [RunStatus.FAILED, RunStatus.FAILED, RunStatus.SUCCESS]
        assert [(a.prompt_tokens, a.completion_tokens) for a in attempts] == [(10, 5)] * 3
        assert [e.payload["run_tokens"] for e in events if e.task_id == task.id
                and e.type in ("agent_failed", "agent_completed")] == [15, 30, 45]
        task = await db.get(Task, task.id)
        assert task.retry_count == 2 and task.error is None
        assert task.output_data["requirements"] == PM_OUTPUT["requirements"]

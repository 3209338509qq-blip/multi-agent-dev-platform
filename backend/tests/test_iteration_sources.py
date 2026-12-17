import json
import os

import pytest

from app.agents import AgentContext
from app.agents.backend import BackendAgent
from app.agents.debug import DebugAgent
from app.agents.frontend import FrontendAgent
from app.llm.fake import FakeProvider
from app.models import AgentRole, TaskStatus


@pytest.mark.parametrize("agent", [BackendAgent, FrontendAgent])
async def test_iteration_passes_only_current_role_source_to_model(tmp_path, agent):
    base = tmp_path / "src" / agent.role.value
    base.mkdir(parents=True)
    (base / "kept.py").write_text("previous_version = 1")
    (base / ".private.py").write_text("sensitive")
    (base / "build").mkdir()
    (base / "build/file.py").write_text("sensitive")
    other = tmp_path / "other.py"
    other.write_text("sensitive")
    os.link(other, base / "linked.py")
    (base / "alias.py").symlink_to(other)
    llm = FakeProvider({"text": '{"files":[{"path":"added.py","content":"extra = 1"}]}'})
    ctx = AgentContext("t", "p", agent.role, "增量", "", workspace_path=tmp_path,
                       config={"iterations": [{"feedback": "保留原文件"}]})
    result = await agent(llm).run(ctx)
    assert result.status == TaskStatus.SUCCESS, result.error
    prompt = llm.last_messages[-1].content
    assert "previous_version = 1" in prompt and "sensitive" not in prompt
    assert (base / "kept.py").read_text() == "previous_version = 1"
    assert (base / "added.py").is_file()


@pytest.mark.parametrize("path", ["tests/test_api.py", "conftest.py", "pytest.ini", "test_x.py", "app.py"])
async def test_debug_rejects_test_changes_and_noop_patches(tmp_path, path):
    base = tmp_path / "src/backend"
    base.mkdir(parents=True)
    (base / "app.py").write_text("broken")
    llm = FakeProvider({"text": json.dumps({"root_cause": "bug", "fixes": [{"path": path, "content": "broken"}]})})
    ctx = AgentContext("t", "p", AgentRole.DEBUG, "调试", "", workspace_path=tmp_path)
    result = await DebugAgent(llm).run(ctx)
    assert result.status == TaskStatus.FAILED
    assert list(base.iterdir()) == [base / "app.py"]

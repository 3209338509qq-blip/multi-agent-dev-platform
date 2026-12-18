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


@pytest.mark.parametrize("agent", [BackendAgent, FrontendAgent, DebugAgent])
@pytest.mark.parametrize("change", ["edit", "delete", "create", "omitted", "unchanged"])
async def test_model_response_respects_local_changes(tmp_path, agent, change):
    role = "backend" if agent is DebugAgent else agent.role.value
    base = tmp_path / "src" / role
    base.mkdir(parents=True)
    target = base / "app.py"
    if change != "create":
        target.write_bytes(b"x" * 60001 if change == "omitted" else b"old\r\n")

    class EditingProvider:
        async def generate_json(self, *args, **kwargs):
            if change in ("edit", "create"):
                target.write_text("manual")
            elif change == "delete":
                target.unlink()
            return {"fixes" if agent is DebugAgent else "files": [
                {"path": "first.py", "content": "other"},
                {"path": "app.py", "content": "generated"},
            ]}

    ctx = AgentContext("t", "p", agent.role, "修改", "", workspace_path=tmp_path,
                       config={"iterations": [{"feedback": "修改 app.py"}]})
    result = await agent(EditingProvider()).run(ctx)
    if change == "unchanged":
        assert result.status == TaskStatus.SUCCESS, result.error
        assert target.read_text() == "generated"
        assert (base / "first.py").read_text() == "other"
    else:
        assert result.status == TaskStatus.FAILED and not result.retryable
        assert "app.py" in result.error
        assert not (base / "first.py").exists()
        if change == "delete":
            assert not target.exists()
        else:
            assert target.read_text() == ("x" * 60001 if change == "omitted" else "manual")


@pytest.mark.parametrize("existing", [False, True])
async def test_write_rechecks_after_manifest_validation(tmp_path, monkeypatch, existing):
    from app.agents import generated_files

    target = tmp_path / "src/backend/app.py"
    target.parent.mkdir(parents=True)
    if existing:
        target.write_text("original")
    write = generated_files.write_text

    def concurrent_edit(*args, **kwargs):
        target.write_text("late edit")
        write(*args, **kwargs)

    monkeypatch.setattr(generated_files, "write_text", concurrent_edit)
    llm = FakeProvider({"text": '{"files":[{"path":"app.py","content":"generated"}]}'})
    ctx = AgentContext("t", "p", AgentRole.BACKEND, "修改", "", workspace_path=tmp_path,
                       config={"iterations": [{"feedback": "更新"}]})
    result = await BackendAgent(llm).run(ctx)
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert target.read_text() == "late edit"


async def test_private_file_excluded_from_context_cannot_be_replaced(tmp_path):
    private = tmp_path / "src/backend/.fixture-secret"
    private.parent.mkdir(parents=True)
    private.write_text("private value")
    llm = FakeProvider({"text": '{"files":[{"path":".fixture-secret","content":"replacement"}]}'})
    ctx = AgentContext("t", "p", AgentRole.BACKEND, "修改", "", workspace_path=tmp_path,
                       config={"iterations": [{"feedback": "更新"}]})
    result = await BackendAgent(llm).run(ctx)
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert "private value" not in llm.last_messages[-1].content
    assert private.read_text() == "private value"

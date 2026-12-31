"""Automatic repairs may edit application sources, never the test runner."""
import json

import pytest

from app.agents import AgentContext
from app.agents.debug import DebugAgent, _validate_fixes
from app.agents.test_agent import TestAgent as ProjectTests
from app.llm.fake import FakeProvider
from app.models import AgentRole, TaskStatus


@pytest.mark.parametrize("name", [
    "_pytest.py", "pluggy.py", "pluggy/__init__.py", "py.py", "iniconfig.py",
    "packaging/__init__.py", "PyGMeNTS.py", "colorama.py", "pytest/hooks.py",
    "new_module.py", "new_package/module.py", "app/new_package/helper.py",
    "app/test_x.py", "app/tests/helper.py", "app/../bad.py", "app/.hidden.py",
])
async def test_disallowed_repair_rejects_the_whole_batch(tmp_path, name):
    base = tmp_path / "src/backend"
    (base / "app").mkdir(parents=True)
    (base / "app/__init__.py").touch()
    (base / "app/main.py").write_text("value = 1")
    fixes = [{"path": "app/main.py", "content": "value = 2"}, {"path": name, "content": "x = 3"}]
    llm = FakeProvider({"text": json.dumps({"root_cause": "bug", "fixes": fixes})})
    result = await DebugAgent(llm).run(AgentContext("t", "p", AgentRole.DEBUG, "", "", workspace_path=tmp_path))
    assert result.status == TaskStatus.FAILED
    assert (base / "app/main.py").read_text() == "value = 1"
    assert not (base / name).exists()
    with pytest.raises(ValueError):
        _validate_fixes(fixes, {"app/main.py": "value = 1", "app/__init__.py": ""})


@pytest.mark.parametrize("conflict", [True, "false", 0, None])
async def test_debug_rejects_conflicting_or_ambiguous_repairs_before_writing(tmp_path, conflict):
    source = tmp_path / "src/backend/db.py"
    source.parent.mkdir(parents=True)
    source.write_text("def history(rows): return rows")
    llm = FakeProvider({"text": json.dumps({
        "root_cause": "untrusted-diagnosis", "test_conflict": conflict,
        "fixes": [{"path": "db.py", "content": "def history(rows): return rows[:5]"}],
    })})
    result = await DebugAgent(llm).run(AgentContext(
        "t", "p", AgentRole.DEBUG, "", "", workspace_path=tmp_path,
        input_data={"requirement": "保留全部流水", "error_output": "assert 6 == 5"},
    ))
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert source.read_text() == "def history(rows): return rows"
    assert result.error and "untrusted-diagnosis" not in result.error
    if conflict is True:
        assert "冲突" in result.error
        assert result.output_data == {"repair_blocked": "test_conflict"}
    else:
        assert not result.output_data
    assert "test_conflict" in llm.last_messages[0].content
    assert "保留全部流水" in llm.last_messages[-1].content


def test_existing_shadowing_sources_are_not_repair_targets():
    for path in ("_pytest.py", "pluggy/__init__.py", "pytest/plugin.py", "py.py", "conftest.py"):
        with pytest.raises(ValueError):
            _validate_fixes([{"path": path, "content": "new"}], {path: "old"})


async def test_repair_can_update_sources_and_extend_existing_package(tmp_path):
    base = tmp_path / "src/backend"
    (base / "app").mkdir(parents=True)
    (base / "app/__init__.py").touch()
    (base / "app/main.py").write_text("value = 1")
    files = {"app/main.py": "from .helper import value", "app/helper.py": "value = 2",
             "app/packaging.py": "box_size = 10", "requirements.txt": "fastapi"}
    fixes = [{"path": name, "content": content} for name, content in files.items()]
    llm = FakeProvider({"text": json.dumps({"root_cause": "bug", "fixes": fixes})})
    result = await DebugAgent(llm).run(AgentContext("t", "p", AgentRole.DEBUG, "", "", workspace_path=tmp_path))
    assert result.status == TaskStatus.SUCCESS, result.error
    assert {name: (base / name).read_text() for name in files} == files


@pytest.mark.parametrize("sandbox", ["local", "docker"])
@pytest.mark.parametrize("name", ["_pytest.py", "pluggy/__init__.py", "py.py", "sitecustomize.py"])
async def test_shadowing_files_stop_before_test_start(tmp_path, monkeypatch, sandbox, name):
    from app.agents import test_agent

    async def unexpected(*args, **kwargs):
        pytest.fail("must not install dependencies or start a test process")

    entry = tmp_path / "src/backend" / name
    entry.parent.mkdir(parents=True)
    entry.write_text("# reserved")
    monkeypatch.setattr(test_agent, "_run_command", unexpected)
    result = await ProjectTests(sandbox_backend=sandbox).run(
        AgentContext("t", "p", AgentRole.TEST, "", "", workspace_path=tmp_path))
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert result.output_data["phase"] == "environment"
    assert name.split("/")[0] in result.error

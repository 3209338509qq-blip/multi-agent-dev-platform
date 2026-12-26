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
    if agent is FrontendAgent:
        (base / "index.html").write_text("<p>保留页面</p>")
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
    if agent is FrontendAgent:
        (base / "index.html").write_text("<p>原始页面</p>")
    target = base / "app.py"
    first = "requirements.txt" if agent is DebugAgent else "first.py"
    if change != "create":
        target.write_bytes(b"x" * 60001 if change == "omitted" else b"old\r\n")

    class EditingProvider:
        async def generate_json(self, *args, **kwargs):
            if change in ("edit", "create"):
                target.write_text("manual")
            elif change == "delete":
                target.unlink()
            return {"fixes" if agent is DebugAgent else "files": [
                {"path": first, "content": "other"},
                {"path": "app.py", "content": "generated"},
            ]}

    ctx = AgentContext("t", "p", agent.role, "修改", "", workspace_path=tmp_path,
                       config={"iterations": [{"feedback": "修改 app.py"}]})
    result = await agent(EditingProvider()).run(ctx)
    if change == "unchanged":
        assert result.status == TaskStatus.SUCCESS, result.error
        assert target.read_text() == "generated"
        assert (base / first).read_text() == "other"
    else:
        assert result.status == TaskStatus.FAILED and not result.retryable
        assert "app.py" in result.error
        assert not (base / first).exists()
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


@pytest.mark.parametrize("agent, failure", [
    (BackendAgent, "conflict"), (FrontendAgent, "io"), (DebugAgent, "edit"),
    (BackendAgent, "delete"), (FrontendAgent, "symlink"), (DebugAgent, "edit_new"),
    (BackendAgent, "replace"), (FrontendAgent, "hardlink"),
])
async def test_failed_batch_reverts_only_its_own_writes(tmp_path, monkeypatch, agent, failure):
    from app.agents import generated_files

    role_dir = tmp_path / "src" / ("backend" if agent is DebugAgent else agent.role.value)
    base = role_dir / "app" if agent is DebugAgent else role_dir
    base.mkdir(parents=True)
    if agent is DebugAgent:
        (base / "__init__.py").touch()
    if agent is FrontendAgent:
        (base / "index.html").write_text("<p>原始页面</p>")
    original, added, local, last = [base / name for name in ("a.py", "b.py", "c.py", "d.py")]
    original.write_bytes(b"before\r\n")
    original.chmod(0o750)
    if failure not in {"symlink", "edit_new"}:
        local.write_text("before")
    last.write_text("before")
    outside = tmp_path / "outside.py"
    outside.write_text("generated")
    write = generated_files.write_text
    observed = []

    def fail_last(root, relative, *args, **kwargs):
        if root / relative == last:
            observed.extend(path.read_text() for path in (original, added, local))
            if failure == "io":
                raise OSError("disk full")
            if failure in {"edit", "edit_new"}:
                local.write_text("manual")
            elif failure == "replace":
                # Same bytes, different file. Restoring "before" would undo a local save.
                outside.replace(local)
            elif failure == "hardlink":
                (base / "linked.py").hardlink_to(local)
            elif failure in {"delete", "symlink"}:
                local.unlink()
                if failure == "symlink":
                    local.symlink_to(outside)
            last.write_text("late edit")
        return write(root, relative, *args, **kwargs)

    monkeypatch.setattr(generated_files, "write_text", fail_last)
    files = [{"path": path.relative_to(role_dir).as_posix(), "content": "generated"}
             for path in (original, added, local, last)]
    payload = {"root_cause": "bug", "fixes": files} if agent is DebugAgent else {"files": files}
    llm = FakeProvider({"text": json.dumps(payload)})
    ctx = AgentContext("t", "p", agent.role, "修改", "", workspace_path=tmp_path)
    result = await agent(llm).run(ctx)
    assert observed == ["generated"] * 3
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert last.read_text() == ("before" if failure == "io" else "late edit")
    assert original.read_bytes() == b"before\r\n"
    assert original.stat().st_mode & 0o777 == 0o750
    assert not added.exists()
    assert "d.py" in result.error
    assert not list(base.glob(".madp-*"))
    if failure not in {"io", "conflict"}:
        assert "c.py" in result.error
    if failure == "delete":
        assert not local.exists()
    elif failure in {"replace", "hardlink"}:
        assert local.read_text() == "generated"
    elif failure == "symlink":
        assert local.is_symlink() and local.resolve() == outside
        assert outside.read_text() == "generated"
    else:
        assert local.read_text() == ("manual" if failure in {"edit", "edit_new"} else "before")


async def test_failed_publish_keeps_original_and_cleans_staging_files(tmp_path, monkeypatch):
    base = tmp_path / "src/backend"
    base.mkdir(parents=True)
    target = base / "app.py"
    target.write_text("original")
    files = [{"path": "new.py", "content": "new"}, {"path": "app.py", "content": "changed"}]

    def failed_replace(*args, **kwargs):
        raise OSError("failed to publish")

    monkeypatch.setattr(os, "replace", failed_replace)
    ctx = AgentContext("t", "p", AgentRole.BACKEND, "修改", "", workspace_path=tmp_path)
    result = await BackendAgent(FakeProvider({"text": json.dumps({"files": files})})).run(ctx)
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert "app.py" in result.error
    assert list(base.iterdir()) == [target]
    assert target.read_text() == "original"


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory"])
async def test_preflight_path_conflicts_do_not_retry(tmp_path, kind):
    target = tmp_path / "src/backend/app.py"
    target.parent.mkdir(parents=True)
    outside = tmp_path / "saved.py"
    outside.write_text("original")
    if kind == "directory":
        target.mkdir()
    elif kind == "symlink":
        target.symlink_to(outside)
    else:
        target.hardlink_to(outside)
    ctx = AgentContext("t", "p", AgentRole.BACKEND, "修改", "", workspace_path=tmp_path)
    llm = FakeProvider({"text": '{"files":[{"path":"app.py","content":"replacement"}]}'})
    result = await BackendAgent(llm).run(ctx)
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert "app.py" in result.error
    assert outside.read_text() == "original"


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


async def test_debug_receives_business_rules_alongside_failing_test(tmp_path):
    base = tmp_path / "src/backend"
    base.mkdir(parents=True)
    (base / "calc.py").write_text("value = 0")
    llm = FakeProvider({"text": json.dumps({
        "root_cause": "rounding", "fixes": [{"path": "calc.py", "content": "value = 1"}],
    })})
    ctx = AgentContext("t", "p", AgentRole.DEBUG, "修复", "", workspace_path=tmp_path,
                       input_data={"requirement": "实付额半分进位", "error_output": "assert 0 == 1"})
    result = await DebugAgent(llm).run(ctx)
    assert result.status == TaskStatus.SUCCESS
    prompt = llm.last_messages[-1].content
    assert "实付额半分进位" in prompt and "assert 0 == 1" in prompt and "value = 0" in prompt


@pytest.mark.parametrize("entry", [
    {"path": "README.md", "content": "已实现页面"},
    {"path": "index.html", "content": "  "},
    {"path": "static/index.html", "content": "<p>wrong root</p>"},
])
async def test_frontend_needs_a_runnable_entry_before_first_write(tmp_path, entry):
    llm = FakeProvider({"text": json.dumps({"files": [entry]})})
    ctx = AgentContext("t", "p", AgentRole.FRONTEND, "页面", "", workspace_path=tmp_path)
    result = await FrontendAgent(llm).run(ctx)
    assert result.status == TaskStatus.FAILED and result.retryable
    assert "index.html" in result.error
    assert not (tmp_path / "src").exists()


async def test_frontend_blocks_docs_only_retry_but_accepts_large_existing_page(tmp_path):
    base = tmp_path / "src/frontend"
    base.mkdir(parents=True)
    (base / "README.md").write_text("旧说明")
    ctx = AgentContext("t", "p", AgentRole.FRONTEND, "重试", "", workspace_path=tmp_path)
    llm = FakeProvider({"text": json.dumps({"files": [{"path": "style.css", "content": "p {color:red}"}]})})
    failed = await FrontendAgent(llm).run(ctx)
    assert failed.status == TaskStatus.FAILED and "index.html" in failed.error
    assert not (base / "style.css").exists()
    (base / "index.html").write_text("<p>" + "x" * 65000 + "</p>")
    assert (await FrontendAgent(llm).run(ctx)).status == TaskStatus.SUCCESS
    assert (base / "style.css").exists()


@pytest.mark.parametrize("agent,path", [
    (FrontendAgent, "backend/app.py"), (FrontendAgent, "src/BACKEND/tests/test_api.py"),
    (BackendAgent, "frontend/index.html"), (BackendAgent, "src/Frontend/scripts/main.js"),
])
async def test_mixed_role_manifest_is_rejected_before_any_file_is_written(tmp_path, agent, path):
    entry = "index.html" if agent is FrontendAgent else "app.py"
    llm = FakeProvider({"text": json.dumps({"files": [
        {"path": entry, "content": "valid"},
        {"path": path, "content": "wrong owner"},
    ]})})
    ctx = AgentContext("t", "p", agent.role, "开发", "", workspace_path=tmp_path)
    result = await agent(llm).run(ctx)
    assert result.status == TaskStatus.FAILED and result.retryable
    assert "角色" in result.error and not (tmp_path / "src").exists()

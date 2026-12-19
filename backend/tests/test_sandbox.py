"""TestAgent must enforce the selected backend, including failure and cancellation."""
import asyncio
import os
from pathlib import Path

import pytest

from app.agents import AgentContext
from app.agents import test_agent as runner
from app.models import AgentRole, TaskStatus


@pytest.fixture
def ctx(tmp_path):
    tests = tmp_path / "src/backend/tests"
    tests.mkdir(parents=True)
    (tests / "test_example.py").write_text("""
from pathlib import Path
import os
import pytest
import fastapi

def test_container():
    assert not os.getenv("LLM_API_KEY")
    assert Path("/work/tests/test_example.py").is_file()
    assert Path.cwd() == Path("/tmp/project")
    assert {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}
    assert "NoNewPrivs: 1" in " ".join(Path("/proc/self/status").read_text().split())
    with pytest.raises(OSError):
        Path("/work/should_not_exist").write_text("must not write")
    Path("example.db").touch()
""")
    return AgentContext("test", "project", AgentRole.TEST, "测试", "", workspace_path=tmp_path)


@pytest.mark.parametrize("backend", ["docker", "invalid"])
async def test_no_local_fallback(ctx, monkeypatch, backend):
    monkeypatch.setattr(runner, "which", lambda _: None)
    result = await runner.TestAgent(sandbox_backend=backend).run(ctx)
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert result.output_data["phase"] == "environment"
    assert result.output_data["sandbox"] == backend


async def test_registry_uses_configured_sandbox(ctx, monkeypatch):
    from app.config import get_settings
    from app.agents.registry import create_default_registry

    monkeypatch.setattr(get_settings(), "sandbox_backend", "docker")
    monkeypatch.setattr(get_settings(), "llm_api_key", "fixture")
    monkeypatch.setattr(runner, "which", lambda name: "/bin/docker" if name == "docker" else None)
    calls = []

    async def command(args, cwd, **kwargs):
        calls.append(args)
        report = next(v.removesuffix(":/out:rw") for v in args if v.endswith(":/out:rw"))
        assert Path(report).parent == ctx.workspace_path.resolve()
        assert Path(report).name.startswith(".madp-pytest-")
        (Path(report) / "report.xml").write_text("<testsuite><testcase/></testsuite>")
        return 0, "one pass"

    monkeypatch.setattr(runner, "_run_command", command)
    result = await create_default_registry().get(AgentRole.TEST).run(ctx)
    assert result.status == TaskStatus.SUCCESS
    assert result.output_data["sandbox"] == "docker" and result.output_data["passed"] == 1
    (cmd,) = calls
    assert cmd[:2] == ["/bin/docker", "run"]
    assert cmd[cmd.index("--network") + 1] == "none"
    assert {"--pull=never", "--read-only", "madp-test:local", "--cap-drop=ALL"} <= set(cmd)


async def test_timeout_cleans_only_own_container(ctx, monkeypatch):
    monkeypatch.setattr(runner, "which", lambda _: "docker")
    calls = []

    async def command(args, cwd, **kwargs):
        calls.append(args)
        if args[1] == "run":
            raise asyncio.TimeoutError
        return 0, ""

    monkeypatch.setattr(runner, "_run_command", command)
    result = await runner.TestAgent(sandbox_backend="docker").run(ctx)
    assert not result.retryable and result.status == TaskStatus.FAILED
    run, cleanup = calls
    assert cleanup == ["docker", "rm", "-f", run[run.index("--name") + 1]]
    assert not list(ctx.workspace_path.glob(".madp-pytest-*"))


@pytest.mark.skipif(os.getenv("MADP_DOCKER_TEST") != "1", reason="需 Docker 和 madp-test:local 镜像")
async def test_real_docker_pytest(ctx, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "fixture-must-not-leak")
    agent = runner.TestAgent(sandbox_backend="docker")
    await agent.preflight()
    result = await agent.run(ctx)
    assert result.status == TaskStatus.SUCCESS, result
    assert result.output_data["passed"] == 1
    assert not (ctx.workspace_path / "src/backend/example.db").exists()

    # A real assertion failure should reach Debug, not look like a broken container.
    source = ctx.workspace_path / "src/backend"
    test = source / "tests/test_example.py"
    test.write_text("def test_failure():\n    assert 1 == 2\n")
    failure = await agent.run(ctx)
    assert failure.status == TaskStatus.FAILED and failure.retryable, failure
    assert failure.output_data["failed"] == 1 and failure.output_data["report_valid"]

    # A syntactically valid project without business tests must not be delivered.
    test.unlink()
    (source / "requirements.txt").touch()
    (source / "app.py").write_text("value = 1\n")
    smoke = await agent.run(ctx)
    assert smoke.status == TaskStatus.FAILED and not smoke.retryable, smoke
    assert smoke.output_data["smoke_only"] and smoke.output_data["passed"] == 2, smoke

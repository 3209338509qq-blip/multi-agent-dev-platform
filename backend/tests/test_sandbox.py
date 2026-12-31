"""TestAgent must enforce the selected backend, including failure and cancellation."""
import asyncio
import csv
import os
from pathlib import Path

import pytest

from app.agents import AgentContext
from app.agents import test_agent as runner
from app.models import AgentRole, TaskStatus


IMAGE = "sha256:" + "a" * 64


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
        if args[1] == "image":
            return 0, IMAGE + "\n"
        mount = next(v for v in args if v.endswith(",target=/out"))
        report = next(csv.reader([mount]))[1].removeprefix("source=")
        assert Path(report).parent == ctx.workspace_path.resolve()
        assert Path(report).name.startswith(".madp-pytest-")
        (Path(report) / "report.xml").write_text("<testsuite><testcase/></testsuite>")
        return 0, "one pass"

    monkeypatch.setattr(runner, "_run_command", command)
    result = await create_default_registry().get(AgentRole.TEST).run(ctx)
    assert result.status == TaskStatus.SUCCESS
    assert result.output_data["sandbox"] == "docker" and result.output_data["passed"] == 1
    inspect, cmd = calls
    assert inspect[-1] == "madp-test:local"
    assert result.output_data["image_id"] == IMAGE and "madp-test:local" not in cmd
    assert cmd[:2] == ["/bin/docker", "run"]
    assert cmd[cmd.index("--network") + 1] == "none"
    assert {"--pull=never", "--read-only", IMAGE, "--cap-drop=ALL"} <= set(cmd)


def test_mounts_preserve_paths_with_commas_and_quotes(tmp_path):
    from app.sandbox import build_docker_pytest_command

    root = tmp_path / '订单, "复验"'
    cmd = build_docker_pytest_command("docker", root / "src", root / "out", "tests")
    fields = [next(csv.reader([cmd[i + 1]])) for i, arg in enumerate(cmd) if arg == "--mount"]
    assert fields == [
        ["type=bind", f"source={root.resolve() / 'src'}", "target=/work", "readonly"],
        ["type=bind", f"source={root.resolve() / 'out'}", "target=/out"],
    ]
    assert "-v" not in cmd[:cmd.index("sh")]  # pytest itself still uses verbose output


async def test_unshared_bind_mount_is_non_retryable_and_explains_the_fix(ctx, monkeypatch):
    async def command(args, cwd, **kwargs):
        if args[1] == "image":
            return 0, IMAGE
        return 125, "invalid mount config for type bind: bind source path does not exist"

    monkeypatch.setattr(runner, "which", lambda _: "docker")
    monkeypatch.setattr(runner, "_run_command", command)
    result = await runner.TestAgent(sandbox_backend="docker").run(ctx)
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert result.output_data["phase"] == "environment" and "工作区已共享" in result.error


async def test_timeout_cleans_only_own_container(ctx, monkeypatch):
    monkeypatch.setattr(runner, "which", lambda _: "docker")
    calls = []

    async def command(args, cwd, **kwargs):
        if args[1] == "image":
            return 0, IMAGE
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
    assert result.output_data["image_id"].startswith("sha256:")
    assert await agent.can_reuse_result(result.output_data)
    assert not await agent.can_reuse_result({**result.output_data, "image_id": IMAGE})
    assert not (ctx.workspace_path / "src/backend/example.db").exists()

    # A real assertion failure should reach Debug, not look like a broken container.
    source = ctx.workspace_path / "src/backend"
    test = source / "tests/test_example.py"
    test.write_text("def test_failure():\n    assert 1 == 2\n")
    failure = await agent.run(ctx)
    assert failure.status == TaskStatus.FAILED and failure.retryable, failure
    assert failure.output_data["failed"] == 1 and failure.output_data["report_valid"]

    test.write_text("import pytest\n@pytest.mark.parametrize('case', range(90))\n"
                    "def test_client_binding(unknown_client, case):\n    assert unknown_client\n")
    missing = await agent.run(ctx)
    assert missing.status == TaskStatus.FAILED and missing.output_data["failed"] == 90
    diagnostic = missing.output_data["output"]
    assert "fixture 'unknown_client' not found" in diagnostic
    assert "tests/test_example.py, line " in diagnostic and "/tmp/project/" not in diagnostic
    assert "90 errors" in diagnostic and len(diagnostic) <= 4000

    # A syntactically valid project without business tests must not be delivered.
    test.unlink()
    (source / "requirements.txt").touch()
    (source / "app.py").write_text("value = 1\n")
    smoke = await agent.run(ctx)
    assert smoke.status == TaskStatus.FAILED and not smoke.retryable, smoke
    assert smoke.output_data["smoke_only"] and smoke.output_data["passed"] == 2, smoke


async def test_reuse_tracks_image_not_tag_and_rejects_unavailable_docker(ctx, monkeypatch):
    agent = runner.TestAgent(sandbox_backend="docker")
    monkeypatch.setattr(runner, "which", lambda _: "/bin/docker")
    output = IMAGE

    async def inspect(args, cwd, **kwargs):
        assert args[1:3] == ["image", "inspect"]
        return 0, output

    monkeypatch.setattr(runner, "_run_command", inspect)
    previous = {"sandbox": "docker", "image_id": IMAGE}
    assert await agent.can_reuse_result(previous)
    assert not await agent.can_reuse_result({"sandbox": "docker"})
    output = "sha256:" + "b" * 64
    assert not await agent.can_reuse_result(previous)
    output = "invalid image id"
    assert not await agent.can_reuse_result(previous)
    result = await agent.run(ctx)
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert result.output_data["phase"] == "environment"


async def test_local_reuse_tracks_interpreter_and_uv_without_exposing_paths(tmp_path, monkeypatch):
    python = tmp_path / "python"
    uv = tmp_path / "uv"
    python.write_bytes(b"python")
    uv.write_bytes(b"uv")
    monkeypatch.setattr(runner, "which", lambda name: str(tmp_path / name))
    agent = runner.TestAgent(python="python")
    revision = agent._local_revision()
    previous = {"sandbox": "local", "runtime_revision": revision}
    assert len(revision) == 64 and str(tmp_path) not in revision
    assert await agent.can_reuse_result(previous)
    assert not await agent.can_reuse_result({"sandbox": "local"})
    assert not await agent.can_reuse_result({**previous, "sandbox": "docker"})
    assert not await runner.TestAgent(python="3.12").can_reuse_result(previous)
    uv.write_bytes(b"updated uv")
    assert not await agent.can_reuse_result(previous)
    previous["runtime_revision"] = agent._local_revision()
    python.write_bytes(b"updated python")
    assert not await agent.can_reuse_result(previous)

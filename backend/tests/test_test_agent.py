"""真实执行 pytest，验证 Test Agent 不会把执行错误当作通过。"""
import asyncio
from contextlib import closing, suppress
from importlib.util import find_spec
import os
from pathlib import Path
import signal
import sqlite3
import sys
from zipfile import ZipFile

import pytest

from app.agents import AgentContext
from app.agents.test_agent import SMOKE_TEST, TestAgent as PipelineTestAgent, _run_command
from app.models import AgentRole, TaskStatus


async def run_suite(tmp_path: Path, source: str):
    backend = tmp_path / "src" / "backend"
    (backend / "tests").mkdir(parents=True)
    (backend / "tests" / "test_generated.py").write_text(source)
    ctx = AgentContext(
        task_id="test", project_id="project", agent_role=AgentRole.TEST,
        title="测试", description="", workspace_path=str(tmp_path),
    )
    return await PipelineTestAgent().run(ctx)


@pytest.mark.parametrize(("source", "expected", "passed", "failed"), [
    ("def test_ok():\n    assert 1 + 1 == 2\n", TaskStatus.SUCCESS, 1, 0),
    ("def test_bad():\n    assert False\n", TaskStatus.FAILED, 0, 1),
    ("import nonexistent_generated_dependency\n", TaskStatus.FAILED, 0, 1),
    ("# no tests here\n", TaskStatus.FAILED, 0, 0),
    ("import pytest\n@pytest.mark.skip\ndef test_skipped():\n    pass\n", TaskStatus.FAILED, 0, 0),
])
async def test_real_pytest_outcomes(tmp_path, source, expected, passed, failed):
    result = await run_suite(tmp_path, source)
    assert result.status == expected, result.error
    assert result.output_data["passed"] == passed
    assert result.output_data["failed"] == failed


async def test_failed_pytest_points_at_workspace_source_without_exposing_temp_paths(tmp_path):
    result = await run_suite(tmp_path, "def test_state():\n    assert {'state': 'used'}[5]\n")
    output = result.output_data["output"]
    assert result.status == TaskStatus.FAILED and "KeyError: 5" in output
    assert "tests/test_generated.py:2:" in output and ".madp-pytest-" not in output


async def test_repeated_setup_failures_keep_the_first_missing_fixture_and_final_summary(tmp_path):
    result = await run_suite(tmp_path, """import pytest
@pytest.mark.parametrize("case", range(130))
def test_many_missing_clients(missing_client, case):
    assert missing_client.get('/').status_code == 200
""")
    data = result.output_data
    assert result.status == TaskStatus.FAILED and data["failed"] == data["total"] == 130
    assert "fixture 'missing_client' not found" in data["output"]
    assert "test_many_missing_clients[129]" in data["output"] and "130 errors" in data["output"]
    assert ".madp-pytest-" not in data["output"] and len(data["output"]) <= 4000


async def test_process_output_retains_a_split_failure_header_before_long_logs(tmp_path):
    command = """import os
os.write(1, b'a'*1000000 + b'\\n========== FAIL')
os.write(1, b'URES ==========\\ntests/a.py:8: in test_stop\\nE   ValueError: missing field\\n')
os.write(1, b'z'*2000000 + b'\\nFAILED tests/a.py::test_stop\\n1 failed\\n')
"""
    code, output = await _run_command([sys.executable, "-c", command], tmp_path)
    assert code == 0 and len(output) < 300_000
    assert "ValueError: missing field" in output and output.endswith("1 failed\n")
    report = tmp_path / "result.xml"
    report.write_text("<testsuite><testcase><failure/></testcase></testsuite>")
    data = PipelineTestAgent()._report(report, 1, output, False).output_data
    assert data["failed"] == 1 and len(data["output"]) <= 4000
    assert "tests/a.py:8:" in data["output"] and "FAILED tests/a.py::test_stop" in data["output"]


async def test_small_command_output_and_binary_noise(tmp_path):
    code, output = await _run_command([sys.executable, "-c", r"import os;os.write(1,b'abc\xff\x00def')"], tmp_path)
    assert code == 0 and output == "abc\ufffd\ufffddef"


async def test_timeout_still_terminates_a_child_after_draining_large_output(tmp_path):
    with pytest.raises(asyncio.TimeoutError):
        await _run_command([sys.executable, "-c", "import time;print('x'*500000);time.sleep(15)"],
                           tmp_path, timeout=0.4)


def test_excerpt_preserves_single_lines_and_does_not_invent_a_relative_path():
    from app.agents.process_output import pytest_excerpt
    assert pytest_excerpt("small") == "small"
    summary = "FAILED tests/test_app.py::test_order"
    long = "=========== ERRORS ===========\nfile test_suite.py, line 2\n" + "x" * 8000 + summary
    assert len(pytest_excerpt(long)) <= 4000
    assert pytest_excerpt(long).endswith(summary)
    path = "private.py:42: in test"
    clipped = pytest_excerpt("/unrelated/" + path.ljust(4000))
    assert clipped.startswith("…") and len(clipped) == 4000


def test_diagnostic_mapping_only_uses_this_temporary_copy(tmp_path):
    from app.agents.test_agent import _local_diagnostics

    actual, link = tmp_path / "work", tmp_path / "alias"
    actual.mkdir()
    link.symlink_to(actual, target_is_directory=True)
    for root in (actual, link):
        log = f"{root}/src/backend/tests/test_api.py:9: KeyError\n{root}/venv/bin/python\n{root}-other/test.py"
        assert _local_diagnostics(log, link) == f"src/backend/tests/test_api.py:9: KeyError\n<test>/venv/bin/python\n{root}-other/test.py"


async def test_local_pytest_uses_a_clean_exportable_copy_on_every_run(tmp_path):
    from app.services.artifacts import workspace_revision

    workspace = tmp_path / "projects/project"
    backend = workspace / "src/backend"
    (backend / "tests").mkdir(parents=True)
    (backend.parent / "frontend").mkdir()
    (backend.parent / "frontend/index.html").write_text("inventory")
    (backend / ".env").write_text("private")
    (backend / "cache.pyc").write_bytes(b"stale")
    (backend / "app.py").write_text("SKU = 'A-1'\n")
    db = backend / "inventory.sqlite3"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE stock (sku TEXT)")
        conn.execute("INSERT INTO stock VALUES ('existing')")
    (backend / "tests/test_stock.py").write_text("""
from pathlib import Path
import sqlite3
from app import SKU

def test_stock():
    with sqlite3.connect('inventory.sqlite3') as db:
        db.execute('CREATE TABLE stock (sku TEXT)')
        db.execute('INSERT INTO stock VALUES (?)', (SKU,))
        assert db.execute('SELECT sku FROM stock').fetchall() == [('A-1',)]
    assert Path('../frontend/index.html').read_text() == 'inventory'
    assert not Path('.env').exists() and not Path('cache.pyc').exists()
    Path('report.json').write_text('{}')
""")
    before = workspace_revision(tmp_path, "project")
    ctx = AgentContext("t", "project", AgentRole.TEST, "测试", "", workspace_path=str(workspace))
    for _ in range(2):
        result = await PipelineTestAgent().run(ctx)
        assert result.status == TaskStatus.SUCCESS, result.output_data
        assert result.output_data["passed"] == 1
        assert workspace_revision(tmp_path, "project") == before
        assert not (backend / ".pytest_cache").exists()
        assert not (backend / "report.json").exists()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT sku FROM stock").fetchall() == [("existing",)]


async def test_local_copy_failure_stops_before_install_or_execution(tmp_path, monkeypatch):
    from app.agents import test_agent
    from app.services import artifacts

    async def no_command(*args, **kwargs):
        pytest.fail("must not fall back to the original project")

    monkeypatch.setattr(test_agent, "_run_command", no_command)
    monkeypatch.setattr(artifacts, "MAX_FILE_BYTES", 1)
    result = await run_suite(tmp_path, "def test_example():\n    assert True\n")
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert result.output_data["phase"] == "environment"
    assert "复制测试源码失败" in result.error


async def test_smoke_checks_python_syntax(tmp_path):
    backend = tmp_path / "src" / "backend"
    backend.mkdir(parents=True)
    (backend / "app.py").write_text("def broken(:\n")
    # No requirements file: the smoke suite must also flag the missing manifest.
    ctx = AgentContext(
        task_id="test", project_id="project", agent_role=AgentRole.TEST,
        title="测试", description="", workspace_path=str(tmp_path),
    )
    result = await PipelineTestAgent().run(ctx)
    assert result.status == TaskStatus.FAILED
    assert result.output_data["failed"] == 2
    assert not (backend / "tests" / "test_smoke.py").exists()


async def test_legacy_smoke_is_not_counted_as_a_project_test(tmp_path):
    backend = tmp_path / "src/backend"
    tests = backend / "tests"
    tests.mkdir(parents=True)
    (backend / "app.py").write_text("value = 1\n")
    (tests / "test_smoke.py").write_text(SMOKE_TEST)
    ctx = AgentContext(
        task_id="test", project_id="project", agent_role=AgentRole.TEST,
        title="测试", description="", workspace_path=str(tmp_path),
    )
    result = await PipelineTestAgent().run(ctx)
    assert result.status == TaskStatus.FAILED
    assert result.output_data["smoke_only"]

    (tests / "app_test.py").write_text("def test_explicit():\n    assert True\n")
    result = await PipelineTestAgent().run(ctx)
    assert result.status == TaskStatus.SUCCESS
    assert result.output_data["total"] == 1


async def test_successful_diagnostics_do_not_pass_without_project_tests(tmp_path):
    backend = tmp_path / "src/backend"
    backend.mkdir(parents=True)
    (backend / "app.py").write_text("value = 1\n")
    (backend / "requirements.txt").touch()
    ctx = AgentContext(
        task_id="test", project_id="project", agent_role=AgentRole.TEST,
        title="测试", description="", workspace_path=str(tmp_path),
    )
    result = await PipelineTestAgent().run(ctx)
    assert result.output_data["passed"] == 2
    assert result.output_data["smoke_only"]
    assert result.status == TaskStatus.FAILED


async def test_install_failure_stops_before_pytest(tmp_path, monkeypatch):
    import app.agents.test_agent as agent_module
    backend = tmp_path / "src/backend"
    backend.mkdir(parents=True)
    (backend / "requirements.txt").write_text("nonexistent-package\n")
    calls = []

    async def command(args, cwd, **options):
        calls.append(args[2])
        if args[2] == "venv":
            assert args[args.index("--python") + 1] == "3.12"
        return (0, "") if args[2] == "venv" else (1, "dependency resolution failed")

    monkeypatch.setattr(agent_module, "_run_command", command)
    result = await PipelineTestAgent(python="3.12").run(AgentContext(
        task_id="test", project_id="project", agent_role=AgentRole.TEST,
        title="测试", description="", workspace_path=str(tmp_path),
    ))
    assert result.status == TaskStatus.FAILED
    assert result.output_data["phase"] == "install"
    assert calls == ["venv", "pip"]


async def test_nonzero_exit_without_failed_cases_is_failure(tmp_path, monkeypatch):
    import app.agents.test_agent as agent_module
    async def command(args, cwd, **kwargs):
        return (4, "pytest command line error") if args[1:3] == ["-m", "pytest"] else (0, "")

    monkeypatch.setattr(agent_module, "_run_command", command)
    result = await run_suite(tmp_path, "def test_ok():\n    pass\n")
    assert result.status == TaskStatus.FAILED
    assert result.output_data["exit_code"] == 4
    assert result.output_data["report_valid"] is False


async def test_project_dependency_is_installed_only_in_temporary_environment(tmp_path):
    backend = tmp_path / "src/backend"
    tests = backend / "tests"
    tests.mkdir(parents=True)
    name = "madp_isolation_fixture"
    wheel = tmp_path / f"{name}-1.0-py3-none-any.whl"
    dist_info = f"{name}-1.0.dist-info"
    entries = {
        f"{name}.py": "VALUE = 42\n",
        f"{dist_info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n",
        f"{dist_info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = f"{dist_info}/RECORD"
    with ZipFile(wheel, "w") as archive:
        for path, content in entries.items():
            archive.writestr(path, content)
        archive.writestr(record, "".join(f"{path},,\n" for path in [*entries, record]))
    (backend / "requirements.txt").write_text(str(wheel) + "\n")
    marker = tmp_path / "test-venv-path"
    (tests / "test_dependencies.py").write_text(
        f"""import os
from pathlib import Path
import sys
import madp_isolation_fixture

def test_dependency():
    assert madp_isolation_fixture.VALUE == 42
    assert sys.prefix == os.environ["VIRTUAL_ENV"]
    assert sys.prefix != sys.base_prefix
    Path({str(marker)!r}).write_text(sys.prefix)
"""
    )
    assert find_spec(name) is None
    result = await PipelineTestAgent().run(AgentContext(
        task_id="test", project_id="project", agent_role=AgentRole.TEST,
        title="测试", description="", workspace_path=str(tmp_path),
    ))
    assert result.status == TaskStatus.SUCCESS, result.output_data
    assert find_spec(name) is None
    assert not Path(marker.read_text()).exists()


@pytest.mark.skipif(os.name != "posix", reason="独立进程组回收仅在 POSIX 上验证")
async def test_cancellation_reaps_subprocess_group(tmp_path):
    ready = tmp_path / "child-pid"
    child = "import os,time; from pathlib import Path; Path('child-pid').write_text(str(os.getpid())); time.sleep(30)"
    parent = "import subprocess,sys; subprocess.Popen([sys.executable, '-c', sys.argv[1]]).wait()"
    command = asyncio.create_task(_run_command([sys.executable, "-c", parent, child], tmp_path))
    try:
        async with asyncio.timeout(3):
            while not ready.exists() or not ready.read_text():
                await asyncio.sleep(0.01)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            # 孙进程继承了 stdout，整个进程组退出后 communicate 才能结束。
            await asyncio.wait_for(asyncio.shield(command), timeout=3)
    finally:
        if not command.done():
            if ready.exists() and ready.read_text():
                with suppress(ProcessLookupError):
                    os.kill(int(ready.read_text()), signal.SIGKILL)
            command.cancel()
            await asyncio.gather(command, return_exceptions=True)


async def test_local_pytest_disables_cache_provider(tmp_path, monkeypatch):
    from app.agents import test_agent
    from app.agents.git import DEFAULT_GITIGNORE

    commands = []
    run = test_agent._run_command

    async def record(args, *positional, **kwargs):
        if args[1:3] == ["-m", "pytest"]:
            commands.append(args)
        return await run(args, *positional, **kwargs)

    monkeypatch.setattr(test_agent, "_run_command", record)
    result = await run_suite(tmp_path, (
        "def test_ok(pytestconfig):\n"
        "    assert not pytestconfig.pluginmanager.hasplugin('cacheprovider')\n"
    ))
    assert result.status == TaskStatus.SUCCESS, result.output_data
    assert result.output_data["passed"] == 1
    assert len(commands) == 1
    assert ("-p", "no:cacheprovider") in zip(commands[0], commands[0][1:])
    assert not (tmp_path / "src/backend/.pytest_cache").exists()
    assert ".pytest_cache/" in DEFAULT_GITIGNORE.splitlines()

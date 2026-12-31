"""Opt-in split generation should still publish one complete, validated batch."""
import json

import pytest

from app.agents import AgentContext
from app.agents.backend import BackendAgent
from app.llm.fake import FakeProvider
from app.llm.usage import RunBudget, track_usage
from app.models import AgentRole, TaskStatus

CODE = [{"path": "app.py", "content": "from fastapi import FastAPI\napp = FastAPI()\n"},
        {"path": "requirements.txt", "content": "fastapi\nhttpx\n"}]
TESTS = [{"path": "tests/test_app.py", "content": "def test_app():\n    from app import app\n    assert app.routes\n"}]

CLIENT_SUITE = """import pytest
from fastapi.testclient import TestClient
from app import app

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'ledger.db'))
    with TestClient(app) as c:
        yield c

def test_empty(c):
    assert c.get('/orders').json() == []

@pytest.mark.parametrize('order', ['A', 'B'])
def test_pay(c, order):
    assert c.post('/orders/' + order + '/pay').status_code == 404
"""


class Provider(FakeProvider):
    def __init__(self, *batches, before_tests=None):
        super().__init__()
        self.batches = iter(batches)
        self.before_tests = before_tests
        self.requests = []

    async def generate_json(self, messages, **args):
        self.requests.append([m.content for m in messages])
        if len(self.requests) == 2 and self.before_tests:
            self.before_tests()
        self._script = {"text": json.dumps({"files": next(self.batches)})}
        return await super().generate_json(messages, **args)


def context(path):
    return AgentContext("t", "p", AgentRole.BACKEND, "后端", "", workspace_path=str(path),
                        input_data={"project_name": "城际", "requirement": "临时数据库，独立验收"})


async def test_two_generations_charge_one_meter_publish_after_both_succeed(tmp_path):
    root = tmp_path / "src/backend"

    def no_intermediate_files():
        assert not root.exists()

    llm = Provider(CODE, TESTS, before_tests=no_intermediate_files)
    with track_usage(RunBudget(1000)) as meter:
        result = await BackendAgent(llm, split_tests=True).run(context(tmp_path))
    assert result.status == TaskStatus.SUCCESS
    assert result.output_data["files_written"] == [f["path"] for f in CODE + TESTS]
    assert all((root / f["path"]).read_text() == f["content"] for f in CODE + TESTS)
    assert meter.calls == llm.call_count == 2
    assert meter.total_tokens == meter.budget.used == 160
    assert all("临时数据库，独立验收" in messages[1] for messages in llm.requests)
    assert "from fastapi import FastAPI" not in llm.requests[0][1]
    assert "from fastapi import FastAPI" in llm.requests[1][1]
    assert "对象按字段名读取" in llm.requests[1][0]
    assert llm.requests[1][1].index("测试辅助函数的返回类型") > llm.requests[1][1].index("from fastapi import FastAPI")
    assert "禁止对成功响应调用错误断言函数" in llm.requests[1][0]
    assert llm.requests[1][1].endswith("每次请求都要显式指定变化的步骤和版本，成功与失败要使用对应的断言。")


async def test_bind_new_client_at_generation_before_tests_run_without_changing_a_case(tmp_path):
    tests = [{"path": "tests/test_app.py", "content": CLIENT_SUITE}]
    llm = Provider(CODE, tests)
    result = await BackendAgent(llm, split_tests=True).run(context(tmp_path))
    assert result.status == TaskStatus.SUCCESS and llm.call_count == 2
    text = (tmp_path / "src/backend/tests/test_app.py").read_text()
    assert text == CLIENT_SUITE.replace("@pytest.fixture\n", '@pytest.fixture(name="c")\n')
    assert "client" in result.output_data["summary"] and "夹具" in result.output_data["summary"]


@pytest.mark.parametrize("suite", [
    CLIENT_SUITE.replace("def client(", "def c("),
    CLIENT_SUITE.replace("test_pay(c,", "test_pay(client,"),
    CLIENT_SUITE.replace("@pytest.fixture", "@pytest.fixture(name='custom')"),
    CLIENT_SUITE.replace("yield c", "yield other"),
    CLIENT_SUITE.replace("TestClient(app)", "OtherClient(app)"),
    CLIENT_SUITE.replace("parametrize('order'", "parametrize('c,order'"),
    CLIENT_SUITE + "\n@pytest.fixture\ndef c(): return 0\n",
    CLIENT_SUITE + "\nfrom helpers import c\n",
    CLIENT_SUITE + "\npytest_plugins = ['external']\n",
    CLIENT_SUITE + "\npytest = other\n",
    CLIENT_SUITE + "\ndef c(): return 9\n",
    CLIENT_SUITE.replace("monkeypatch):", "monkeypatch):\n    def inner(): pass"),
    CLIENT_SUITE.replace("test_empty(c)", "test_empty(c=None)"),
    CLIENT_SUITE + "\nclass TestFlow: pass\n",
    CLIENT_SUITE + "\ndef broken(:\n",
])
def test_do_not_guess_at_custom_fixture_resolution(suite):
    from app.agents.client_fixture import bind_client
    assert bind_client(suite) is None


def test_client_binding_preserves_all_line_endings_and_non_ascii_content():
    from app.agents.client_fixture import bind_client
    source = ('"第一行\f同一行"\n' + CLIENT_SUITE).replace("\n", "\r\n")
    bound, _ = bind_client(source)
    assert bound == source.replace("@pytest.fixture\r\n", '@pytest.fixture(name="c")\r\n')


@pytest.mark.parametrize("source", ["existing", "conftest", "multiple", "combined"])
async def test_existing_or_custom_suites_keep_their_own_fixture_bindings(tmp_path, source):
    code = CODE
    tests = [{"path": "tests/test_app.py", "content": CLIENT_SUITE}]
    if source == "existing":
        root = tmp_path / "src/backend"
        root.mkdir(parents=True)
        (root / "app.py").write_text("original")
    elif source == "conftest":
        code = CODE + [{"path": "conftest.py", "content": "# user fixtures"}]
    elif source == "multiple":
        tests.append({"path": "tests/helper.py", "content": "# helper"})
    llm = Provider(code + tests) if source in {"combined", "existing"} else Provider(code, tests)
    result = await BackendAgent(llm, split_tests=source != "combined").run(context(tmp_path))
    assert result.status == TaskStatus.SUCCESS
    assert (tmp_path / "src/backend/tests/test_app.py").read_text() == CLIENT_SUITE


@pytest.mark.parametrize("code", [[], CODE[:1], CODE[1:], CODE + TESTS,
                                   CODE + [{"path": "../bad", "content": "x"}],
                                   CODE + [{"path": "extra.py", "content": "x" * 60001}]])
async def test_invalid_implementation_never_requests_tests(tmp_path, code):
    llm = Provider(code, TESTS)
    result = await BackendAgent(llm, split_tests=True).run(context(tmp_path))
    assert result.status == TaskStatus.FAILED and llm.call_count == 1
    assert not (tmp_path / "src").exists()


@pytest.mark.parametrize("tests", [[], CODE, TESTS + CODE, TESTS + [{"path": "tests/report.md", "content": "x"}],
                                    [{"path": "tests/test_api.py", "content": " "}],
                                    [{"path": "tests/fixtures.py", "content": "x"}]])
async def test_bad_second_stage_never_leaks_first_stage(tmp_path, tests):
    llm = Provider(CODE, tests)
    result = await BackendAgent(llm, split_tests=True).run(context(tmp_path))
    assert result.status == TaskStatus.FAILED and llm.call_count == 2
    assert not (tmp_path / "src").exists()


async def test_edit_during_second_stage_wins_and_prevents_partial_output(tmp_path):
    root = tmp_path / "src/backend"

    def edit():
        root.mkdir(parents=True)
        (root / "app.py").write_text("local edit")

    llm = Provider(CODE, TESTS, before_tests=edit)
    result = await BackendAgent(llm, split_tests=True).run(context(tmp_path))
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert [file.name for file in root.iterdir()] == ["app.py"]
    assert (root / "app.py").read_text() == "local edit"


async def test_second_call_obeys_budget_and_does_not_write_partial_sources(tmp_path):
    llm = Provider(CODE, TESTS)
    with track_usage(RunBudget(80)) as meter:
        result = await BackendAgent(llm, split_tests=True).run(context(tmp_path))
    assert result.status == TaskStatus.FAILED and "预算" in result.error
    assert meter.budget.used == 80 and meter.permanent_failure and llm.call_count == 1
    assert not (tmp_path / "src").exists()


@pytest.mark.parametrize("split,existing", [(False, False), (True, True)])
async def test_single_call_default_and_iterations(tmp_path, split, existing):
    root = tmp_path / "src/backend"
    if existing:
        root.mkdir(parents=True)
        (root / "app.py").write_text("original")
    llm = Provider(CODE + TESTS)
    result = await BackendAgent(llm, split_tests=split).run(context(tmp_path))
    assert result.status == TaskStatus.SUCCESS and llm.call_count == 1
    assert ("original" in llm.requests[0][1]) is existing

"""Positive and negative checks through the project API and Agent boundaries."""

import json

import pytest

from app.agents import AgentContext, AgentResult, ScriptedAgent
from app.agents.frontend import FrontendAgent
from app.agents.generated_files import write_generated_files
from app.agents.pm import PMAgent
from app.agents.review import ReviewAgent
from app.llm.fake import FakeProvider
from app.models import AgentRole, TaskStatus
from test_project_lifecycle import client, isolated_project_db, wait_for_status


@pytest.mark.parametrize("selection", [
    None, "acceptance-plan", {"name": "acceptance-plan"},
    ["unknown"], ["acceptance-plan", "acceptance-plan"], [17], ["../local"],
])
async def test_invalid_skill_selection_never_creates_project(client, selection):
    response = await client.post("/api/projects", json={
        "name": "技能校验", "requirement": "测试输入", "config": {"skill_ids": selection},
    })
    assert response.status_code == 422
    assert (await client.get("/api/projects")).json() == []


async def test_role_specific_skills_and_failure_diagnostics(client, isolated_project_db):
    plan = {"project_name": "回归", "requirements": [{"id": "FR-1"}], "acceptance_criteria": ["支持中文"],
            "tasks": [
                {"role": "architect"},
                {"role": "backend", "depends_on": ["architect"]},
                {"role": "frontend", "depends_on": ["architect"]},
                {"role": "test", "depends_on": ["backend", "frontend"]},
                {"role": "review", "depends_on": ["test"]},
                {"role": "git", "depends_on": ["review"]},
            ]}
    pm = FakeProvider({"text": json.dumps(plan)})
    frontend = FakeProvider({"text": json.dumps({"files": [{"path": "index.html", "content": "验收"}]})})
    isolated_project_db.register(PMAgent(pm))
    isolated_project_db.register(ScriptedAgent(AgentRole.ARCHITECT))
    isolated_project_db.register(ScriptedAgent(AgentRole.BACKEND))
    isolated_project_db.register(FrontendAgent(frontend))

    class FailedTest(ScriptedAgent):
        async def run(self, ctx):
            return AgentResult(TaskStatus.FAILED, {"phase": "install", "output": "fixture dependency failure"},
                               "依赖安装失败")

    isolated_project_db.register(FailedTest(AgentRole.TEST))
    available = (await client.get("/api/skills")).json()
    assert {skill["name"] for skill in available} == {
        "acceptance-plan", "webapp-testing", "verification-before-completion",
    }
    assert all("instructions" not in skill and "body_offset" not in skill for skill in available)
    project = await client.post("/api/projects", json={
        "name": "回归", "requirement": "保留这条原需求",
        "config": {"skill_ids": ["acceptance-plan", "webapp-testing"], "test_flag": "kept"},
    })
    assert project.status_code == 201
    assert project.json()["config"]["test_flag"] == "kept"
    path = "/api/projects/" + project.json()["id"]
    assert (await client.post(path + "/run")).status_code == 200
    finished = await wait_for_status(client, path, "failed")
    tasks = {task["agent_role"]: task for task in finished["tasks"]}
    assert tasks["test"]["output_data"] == {"phase": "install", "output": "fixture dependency failure"}
    assert tasks["review"]["status"] == tasks["git"]["status"] == "blocked"
    assert "## 技能 acceptance-plan" in pm.last_messages[0].content
    assert "## 技能 webapp-testing" in frontend.last_messages[0].content
    assert "acceptance-plan" not in frontend.last_messages[0].content
    assert "保留这条原需求" in frontend.last_messages[1].content
    events = (await client.get(path + "/events")).json()
    observed = {event["payload"]["role"]: event["payload"]["skill_ids"]
                for event in events if event["type"] == "agent_started"}
    assert observed == {"pm": ["acceptance-plan"], "architect": [], "backend": [],
                        "frontend": ["webapp-testing"], "test": []}
    assert [event["type"] for event in events].count("project_failed") == 1


async def test_review_uses_only_actual_test_summary(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "main.py").write_text("answer = 42")
    llm = FakeProvider({"text": '{"verdict": "REQUEST_CHANGES", "summary": "缺陷", "issues": []}'})
    result = await ReviewAgent(llm).run(AgentContext(
        "t", "p", AgentRole.REVIEW, "审查", "", workspace_path=str(tmp_path),
        input_data={"upstream_outputs": {"test": {"agent_role": "test", "output_data": {
            "passed": 9, "skipped": 1, "exit_code": 0, "output": "irrelevant raw log",
        }}}},
    ))
    assert result.status == TaskStatus.FAILED
    message = llm.last_messages[-1].content
    assert '"passed": 9' in message and '"skipped": 1' in message
    assert "irrelevant raw log" not in message


async def test_generation_and_review_cover_browser_json_requests(tmp_path):
    frontend = FakeProvider({"text": '{"files":[{"path":"index.html","content":"<main>验收</main>"}]}'})
    review = FakeProvider({"text": '{"verdict":"APPROVE","summary":"完成"}'})
    for agent, provider in [(FrontendAgent(frontend), frontend), (ReviewAgent(review), review)]:
        result = await agent.run(AgentContext(
            "t", "p", agent.role, "JSON 接口", "", workspace_path=str(tmp_path),
        ))
        assert result.status == TaskStatus.SUCCESS
        prompt = provider.last_messages[0].content
        for term in ("JSON.stringify", "Content-Type", "application/json", "text/plain", "数组", "包装字段"):
            assert term in prompt


@pytest.mark.parametrize("entries", [
    [], [{"content": "缺路径"}],
    [{"path": "../outside.txt", "content": "越界"}],
    [{"path": "/absolute.txt", "content": "越界"}],
    [{"path": "C:/elsewhere.txt", "content": "越界"}],
    [{"path": "same.txt", "content": "第一次"}, {"path": "same.txt", "content": "重复"}],
    [{"path": "folder", "content": "文件"}, {"path": "FOLDER/child.txt", "content": "冲突"}],
    [{"path": "Readme.txt", "content": "内容"}, {"path": "README.txt", "content": "大小写冲突"}],
    [{"path": ".Git/config", "content": "内部目录"}],
])
def test_malformed_model_files_are_rejected_before_writes(tmp_path, entries):
    ctx = AgentContext("t", "p", AgentRole.BACKEND, "编码", "", workspace_path=str(tmp_path))
    if entries:
        entries = [{"path": "would-be-written.txt", "content": "有效内容"}, *entries]
    with pytest.raises(ValueError):
        write_generated_files(ctx, entries)
    assert list(tmp_path.iterdir()) == []


def test_model_cannot_write_through_symlink(tmp_path):
    workspace = tmp_path / "workspace"
    destination = tmp_path / "outside"
    destination.mkdir()
    root = workspace / "src" / "frontend"
    root.mkdir(parents=True)
    (root / "linked").symlink_to(destination, target_is_directory=True)
    ctx = AgentContext("t", "p", AgentRole.FRONTEND, "编码", "", workspace_path=str(workspace))
    with pytest.raises(ValueError):
        write_generated_files(ctx, [{"path": "linked/file.txt", "content": "越界"}])
    assert list(destination.iterdir()) == []

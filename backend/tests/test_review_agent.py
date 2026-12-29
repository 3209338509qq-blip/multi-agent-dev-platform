from app.agents import AgentContext
from app.agents.review import ReviewAgent
from app.llm.fake import FakeProvider
from app.models import AgentRole, TaskStatus


async def test_review_reads_related_frontend_source_after_large_backend_files(tmp_path):
    backend = tmp_path / "src" / "backend"
    frontend = tmp_path / "src" / "frontend"
    backend.mkdir(parents=True)
    frontend.mkdir()
    (backend / "main.py").write_text("# backend\n" * 1200, encoding="utf-8")
    (backend / "README.md").write_text("仅供本机学习", encoding="utf-8")
    (backend / ".env").write_text("fixture-hidden-value", encoding="utf-8")
    (frontend / "index.html").write_text("<p>验收页面</p>", encoding="utf-8")

    llm = FakeProvider(script={"text": '{"verdict":"APPROVE","summary":"通过"}'})
    result = await ReviewAgent(llm).run(AgentContext(
        task_id="review", project_id="fixture", agent_role=AgentRole.REVIEW,
        title="代码审查", description="", workspace_path=str(tmp_path),
        input_data={"requirement": "个人词汇练习"},
    ))

    assert result.status == TaskStatus.SUCCESS
    prompt = llm.last_messages[-1].content
    assert "个人词汇练习" in prompt
    assert "仅供本机学习" in prompt
    assert "frontend/index.html" in prompt and "验收页面" in prompt
    assert "fixture-hidden-value" not in prompt


async def run_review(tmp_path, response):
    import json
    backend = tmp_path / "src" / "backend"
    backend.mkdir(parents=True, exist_ok=True)
    (backend / "app.py").write_text("print(1)", encoding="utf8")
    llm = FakeProvider(script={"text": json.dumps(response)})
    return await ReviewAgent(llm).run(AgentContext(
        task_id="review", project_id="fixture", agent_role=AgentRole.REVIEW,
        title="代码审查", description="", workspace_path=str(tmp_path),
    ))


async def test_invalid_review_never_grants_approval_or_overwrites_original_report(tmp_path):
    report = tmp_path / "docs" / "review_report.md"
    report.parent.mkdir()
    report.write_text("上次审查", encoding="utf8")
    for bad in [
        {"verdict": "APPROVED"}, {"verdict": True}, {"summary": "  "}, {"summary": []},
        {"issues": "pass"}, {"issues": None}, {"issues": [False]}, {"report": True},
        {"issues": [{"description": "问题", "line": True}]},
        {"issues": [{"description": "问题", "file": ["a.py"]}]},
        {"issues": [{"description": "问题", "suggestion": {}}]},
        {"issues": [{"description": ""}]}, {"issues": [{"title": "缺少描述"}]},
    ]:
        result = await run_review(tmp_path, {
            "verdict": "APPROVE", "summary": "不应发布的回复", "report": "不应发布的回复", **bad,
        })
        assert result.status == TaskStatus.FAILED and result.retryable
        assert "JSON" in result.error and "不应发布的回复" not in result.error
        assert report.read_text(encoding="utf8") == "上次审查"


async def test_review_empty_markdown_uses_summary_and_keeps_rejection_final(tmp_path):
    review = {"verdict": "REQUEST_CHANGES", "summary": "需修复", "report": "   ",
              "issues": ["旧版文本", {"description": "问题", "line": 42}]}
    result = await run_review(tmp_path, review)
    assert result.status == TaskStatus.FAILED and not result.retryable
    assert result.output_data == review
    assert (tmp_path / "docs" / "review_report.md").read_text(encoding="utf8") == "需修复"

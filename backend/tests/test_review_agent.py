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

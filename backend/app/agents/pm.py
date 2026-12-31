"""PM Agent：需求分析 + 任务拆解。

职责：理解用户需求 → 功能/非功能需求 → 验收标准 → 任务拆解（含依赖）。
输出结构化 JSON，自动创建后续任务到数据库。
"""
from __future__ import annotations
import logging

from app.agents import AgentContext, AgentResult, BaseAgent
from app.llm import ChatMessage, LLMProvider, SchemaValidationError
from app.models import AgentRole, TaskStatus
from app.orchestrator.task_plan import validate_task_plan

logger = logging.getLogger("madp.agents.pm")

PM_SYSTEM_PROMPT = """你是一个资深产品经理（PM Agent）。你的任务是分析用户的软件需求并输出结构化 JSON。

输出格式要求（严格 JSON，不要输出其他内容）：
{
  "project_name": "项目名称",
  "description": "一句话项目描述",
  "requirements": [
    {"id": "FR-1", "type": "functional", "description": "功能需求描述", "priority": "high/medium/low"},
    {"id": "NFR-1", "type": "non_functional", "description": "非功能需求描述", "priority": "high/medium/low"}
  ],
  "acceptance_criteria": ["验收标准1", "验收标准2"],
  "tasks": [
    {"role": "architect", "title": "任务标题", "description": "任务描述", "depends_on": []},
    {"role": "backend", "title": "任务标题", "description": "任务描述", "depends_on": ["architect"]},
    {"role": "frontend", "title": "任务标题", "description": "任务描述", "depends_on": ["architect"]},
    {"role": "test", "title": "任务标题", "description": "任务描述", "depends_on": ["backend", "frontend"]},
    {"role": "review", "title": "代码审查", "description": "审查全部代码质量", "depends_on": ["test"]},
    {"role": "git", "title": "Git 提交", "description": "提交已审查代码", "depends_on": ["review"]}
  ]
}

注意：
- tasks 中 depends_on 使用 role 名称作为占位符（如 "architect"），系统会自动替换为真实 task id
- task 角色必须是以下之一：architect, backend, frontend, test, review, git。debug 在测试失败时自动触发，不能作为独立任务
- 必须包含 architect/backend/frontend/test/review/git，且每个角色只能有一个任务
- 第一个 task 必须是 architect（架构设计）
- 每项任务的 title 是 1 到 512 字的短标题，description 是字符串
- backend 和 frontend 可以并行（都依赖 architect）
- test 依赖 backend 和 frontend
- review 依赖 test
- git 依赖 review
- 接口和验收条件用简短的自然语言描述，不要复制长段需求或嵌套示例 JSON。每个对象字段需有完整的键、英文冒号和值
- 区分表单输入格式与网络接口字段类型。保留原始请求中对象、数组及其元素的结构，说明从输入到请求的转换和错误输入的验收条件
"""


PLAN_SCHEMA = {
    "type": "object",
    "required": ["project_name", "requirements", "tasks", "acceptance_criteria"],
    "properties": {
        "project_name": {"type": "string"},
        "description": {"type": "string"},
        "requirements": {"type": "array", "minItems": 1},
        "acceptance_criteria": {"type": "array", "minItems": 1, "items": {"type": "string"}},
        "tasks": {"type": "array"},
    },
}


def _validate_plan(result: dict) -> None:
    invalid = []
    if not isinstance(result["project_name"], str) or not result["project_name"].strip():
        invalid.append("project_name")
    requirements = result["requirements"]
    if not isinstance(requirements, list) or not requirements or not all(
        (isinstance(item, str) and item.strip()) or (isinstance(item, dict) and item)
        for item in requirements
    ):
        invalid.append("requirements")
    criteria = result["acceptance_criteria"]
    if not isinstance(criteria, list) or not criteria or not all(isinstance(c, str) and c.strip() for c in criteria):
        invalid.append("acceptance_criteria")
    if invalid:
        raise SchemaValidationError("需求计划字段为空或格式错误：" + "、".join(invalid), fields=tuple(invalid))
    try:
        validate_task_plan(result["tasks"])
    except ValueError as exc:
        raise SchemaValidationError(str(exc), fields=("tasks",)) from exc


class PMAgent(BaseAgent):
    role = AgentRole.PM
    supports_skills = True

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, ctx: AgentContext) -> AgentResult:
        try:
            requirement = (ctx.input_data or {}).get("requirement", ctx.description)
            fields = (ctx.input_data or {}).get("retry_fields")
            corrections = [field for field in PLAN_SCHEMA["required"] if isinstance(fields, list) and field in fields]
            request = f"请分析以下软件需求：\n\n{requirement}"
            if corrections:
                request += ("\n\n上次输出缺少或未正确填写以下字段：" + "、".join(corrections)
                            + "。请核对字段名、类型和非空内容，重新输出完整 JSON。")
            elif fields == []:
                request += ("\n\n上次输出未能解析为项目计划。请只返回一个完整的 JSON 对象，不加说明或代码围栏。"
                            "使用英文双引号，正确转义字符串内的引号、换行和反斜杠，检查逗号与括号是否完整。")
            messages = [self.system_message(ctx, PM_SYSTEM_PROMPT), ChatMessage(role="user", content=request)]
            result = await self._llm.generate_json(messages, schema=PLAN_SCHEMA, max_tokens=8000)

            _validate_plan(result)

            return AgentResult(
                status=TaskStatus.SUCCESS,
                output_data=result,
            )

        except SchemaValidationError as exc:
            return AgentResult(
                status=TaskStatus.FAILED, error=str(exc),
                # An empty list identifies a format error with no field-level diagnostics.
                # Pass only schema keys to the existing retry, never the rejected response.
                output_data={"retry_fields": list(exc.fields)},
            )
        except Exception as e:
            logger.exception("PM Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

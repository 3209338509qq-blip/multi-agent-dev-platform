"""Architect Agent：技术架构设计。

职责：基于 PM 输出 → 技术选型 → 系统架构 → DB 设计 → API 设计 → 目录结构 → 风险分析。
输出 architecture.md + 结构化 JSON。
"""
from __future__ import annotations
import json
import logging
from pathlib import Path

from app.services.workspace_files import write_text
from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.generated_files import WORKSPACE_GUIDE
from app.agents.request_examples import bind_examples, request_examples
from app.llm import ChatMessage, LLMProvider, SchemaValidationError
from app.models import AgentRole, TaskStatus

logger = logging.getLogger("madp.agents.architect")

ARCHITECT_SYSTEM_PROMPT = """你是一个资深架构师（Architect Agent）。基于 PM 的需求分析，设计完整的技术架构。

输出格式要求（严格 JSON，不要输出其他内容）：
{
  "tech_stack": {
    "backend": "技术栈描述",
    "frontend": "技术栈描述",
    "database": "数据库选择",
    "others": ["其他依赖"]
  },
  "directory_structure": "目录树（字符串，用换行分隔）",
  "api_design": [
    {"method": "GET", "path": "/api/xxx", "description": "描述", "request": null, "response": "响应描述"}
  ],
  "database_schema": [
    {"table": "表名", "columns": [{"name": "列名", "type": "类型", "constraints": "约束"}]}
  ],
  "risks": [
    {"risk": "风险描述", "mitigation": "缓解措施"}
  ],
  "architecture_doc": "简短的 Markdown 架构决策说明"
}

注意：
- 尊重需求中明确指定的数据库和访问方式，未指定时优先使用 FastAPI + SQLAlchemy + SQLite
- 前端使用：单文件 HTML + 嵌入式 JS/CSS（简化部署，避免 Node.js 构建复杂性）
- 或者 React + Vite（如果需求复杂度需要）
- 数据库设计要考虑索引和外键
- 聚焦实际用到的表、接口和关键约束。tech_stack、directory_structure 和 architecture_doc 避免重复已有信息
- 每个 API 只列一次。request 说明参数来源，response 说明状态码和响应体的根类型。区分直接返回数组（200: string[]）与返回含数组字段的对象（200: {items: string[]}）
- 接口请求和响应写成简短的字段说明，不要内嵌序列化 JSON。保留准确的字段名、路径、类型和状态码
- architecture_doc 只概述模块边界、数据流与关键决策，不重复上面的清单，不嵌入示例源码或代码围栏。字符串中的换行须转义
"""

# 后端技术栈约束（引导 LLM 输出符合项目规范的技术选型）
BACKEND_TECH_GUIDE = """
技术栈约束：
- 后端使用 Python 3.12 + FastAPI。需要持久化且无指定方案时默认 SQLAlchemy 2.0
- 数据库默认 SQLite（本地开发）/ PostgreSQL（生产）。要求标准库 sqlite3 时直接使用参数化 SQL
- 前端优先使用单文件 HTML（嵌入式 JS/CSS），复杂项目可用 React+Vite
- 测试使用 pytest
- 按业务边界划分模块，小项目合并相关路由，避免不必要的空文件和分层。架构文档简要说明关键决策
"""


class ArchitectAgent(BaseAgent):
    role = AgentRole.ARCHITECT
    supports_skills = True

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, ctx: AgentContext) -> AgentResult:
        try:
            pm_output = ctx.input_data or {}
            # The orchestrator provides both flattened PM fields and a raw copy
            # for provenance. Send the contract only once, without task metadata.
            brief = {key: pm_output[key] for key in ("description", "requirements", "acceptance_criteria")
                     if key in pm_output}
            requirement = pm_output.get("requirement", ctx.description)
            examples = request_examples(requirement) if isinstance(requirement, str) else {}
            contract = ""
            if examples:
                contract = ("\n从原始请求体示例提取的字段类型（仅用于接口核对）" + json.dumps(examples, ensure_ascii=False)
                            + "\n保留数组和对象的 JSON 层级，字段名后注明具体类型和子字段。输入框内的格式由前端转换。")
            if ctx.description and ctx.description not in (requirement, brief.get("description")):
                brief["architecture_task"] = ctx.description
            correction = ""
            retry_fields = pm_output.get("retry_fields")
            required = ["tech_stack", "api_design", "database_schema", "architecture_doc"]
            if isinstance(retry_fields, list):
                correction = ("上次未生成符合要求的架构对象。只返回完整的 JSON，核对必填字段、双引号和转义，"
                              "将文档压缩为一段简明说明。")
                invalid = [key for key in required if key in retry_fields]
                if invalid:
                    correction += "需要修正的字段为 " + "、".join(invalid) + "。"

            messages = [
                self.system_message(ctx, ARCHITECT_SYSTEM_PROMPT + WORKSPACE_GUIDE + "\n" + BACKEND_TECH_GUIDE),
                ChatMessage(role="user", content=(
                    f"项目名称：{pm_output.get('project_name', 'unknown')}\n"
                    f"原始需求：{requirement}\n"
                    f"需求分析结果：\n{json.dumps(brief, ensure_ascii=False)}\n\n"
                    f"请设计技术架构。以原始需求中的接口约定为准。{contract}{correction}"
                )),
            ]

            schema = {"type": "object", "required": required}
            result = await self._llm.generate_json(messages, schema=schema, max_tokens=8000)
            fields = {"tech_stack": dict, "database_schema": list, "api_design": list, "architecture_doc": str}
            invalid = [key for key, expected in fields.items() if not isinstance(result.get(key), expected)]
            if "architecture_doc" not in invalid and not result["architecture_doc"].strip():
                invalid.append("architecture_doc")
            if invalid:
                raise SchemaValidationError("架构字段为空或格式错误：" + "、".join(invalid), fields=tuple(invalid))
            conflicts = bind_examples(result["api_design"], examples)
            if conflicts:
                raise SchemaValidationError("接口设计与请求体示例不符。" + "。".join(conflicts[:4]), fields=("api_design",))

            # 写 architecture.md 到工作区
            ws_path = Path(ctx.workspace_path)
            ws_path.mkdir(parents=True, exist_ok=True)
            arch_doc = result["architecture_doc"]
            write_text(ws_path, Path("architecture.md"), arch_doc)
            logger.info("Wrote architecture.md (%d chars)", len(arch_doc))

            return AgentResult(
                status=TaskStatus.SUCCESS,
                output_data=result,
            )

        except SchemaValidationError as exc:
            return AgentResult(status=TaskStatus.FAILED, error=str(exc), output_data={"retry_fields": list(exc.fields)})
        except Exception as e:
            logger.exception("Architect Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

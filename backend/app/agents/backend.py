"""Backend Agent：后端代码生成。

基于架构设计生成 FastAPI 后端代码（app.py + models.py + routes/）。
代码写入 workspace/projects/{id}/src/backend/。
"""
from __future__ import annotations
import json
import logging

from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.generated_files import SourceConflict, generation_guide, iteration_context, write_generated_files
from app.llm import ChatMessage, LLMProvider
from app.models import AgentRole, TaskStatus

logger = logging.getLogger("madp.agents.backend")

BACKEND_SYSTEM_PROMPT = """你是一个资深后端工程师（Backend Agent）。基于架构设计，生成完整的后端代码。

输出格式要求（严格 JSON，不要输出其他内容）：
{
  "files": [
    {"path": "app.py", "content": "完整的 Python 代码内容"},
    {"path": "requirements.txt", "content": "依赖列表"},
    {"path": "tests/test_app.py", "content": "pytest 测试代码"}
  ]
}

注意：
- 所有代码必须可运行（import 正确、语法无误）
- 使用 FastAPI + Pydantic v2，持久化遵守需求明确指定的技术方案，否则默认 SQLAlchemy
- 使用 SQLite 时遵守指定的数据库路径，避免共享跨线程连接。测试使用独立临时数据库，确保重复运行互不干扰
- 对有并发写入的业务，在同一事务内完成校验、更新和响应数据读取。用联表查询或读事务保持主记录与明细一致，避免逐行查询
- 日期按指定格式和日历双重校验，避免自动类型转换接受时间戳。区分校验失败与业务冲突，事务失败后释放连接
- 幂等创建应按原始入参判断是否重放，不与可变的当前状态比较。状态变更只影响对应记录，不能打乱列表的原始创建顺序
- 在路径参数与请求体中统一执行需求规定的标识符校验，区分格式错误和合法但不存在的记录
- 对金额、比例等明确舍入规则，使用整数或 Decimal 精确计算，用边界测试验证，避免默认 round 的半偶舍入与需求不符
- 根据功能组织路由，小项目可合并相关接口。示例文件名仅作参考，无需生成空文件或重复封装
- 复用事务管理、校验类型、序列化和测试夹具。在事务中记录每项资源的实际占用与释放，用原始请求判断重放，再执行状态校验
- 标识符必须匹配完整字符串，包含末尾换行时也要拒绝。严格按请求约定输出字段，所有数组保留指定顺序
- 按架构的 API 设计保留路径、请求方法与返回字段，便于已生成的前端直接调用
- tests/ 中必须有真实可执行的 pytest 测试。对有状态业务，先按操作顺序逐步核算期望值，再按接口约定排序。每一步都要核对响应，不要把最终值当作中间状态
- requirements.txt 列出所有依赖
- 不使用任何 mock、TODO、空函数
- 输出运行所需的完整代码、依赖和测试。只生成用户需要的文档，避免重复示例与长篇注释
"""


class BackendAgent(BaseAgent):
    role = AgentRole.BACKEND
    supports_skills = True

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, ctx: AgentContext) -> AgentResult:
        try:
            arch_data = ctx.input_data or {}
            architecture = {
                field: arch_data[field]
                for field in ("tech_stack", "directory_structure", "api_design", "database_schema", "risks", "architecture_doc")
                if field in arch_data
            }
            context, sources = iteration_context(ctx)
            messages = [
                self.system_message(ctx, BACKEND_SYSTEM_PROMPT + generation_guide(ctx)),
                ChatMessage(role="user", content=(
                    f"项目名称：{arch_data.get('project_name', 'unknown')}\n"
                    f"用户需求：{arch_data.get('requirement', '')}\n"
                    f"架构设计：\n{json.dumps(architecture, ensure_ascii=False)}\n\n"
                    f"{context}"
                    + ("请检查现有实现和测试，只返回需要改动的完整文件，避免重发未变动的代码。"
                       if sources else "请生成完整后端代码。")
                )),
            ]

            schema = {
                "type": "object",
                "required": ["files"],
            }

            result = await self._llm.generate_json(messages, schema=schema, max_tokens=24000)

            files_written = write_generated_files(ctx, result.get("files"), sources=sources)

            return AgentResult(
                status=TaskStatus.SUCCESS,
                output_data={"files_written": files_written, "summary": result.get("summary", "")},
            )

        except SourceConflict as exc:
            return AgentResult(status=TaskStatus.FAILED, error=str(exc), retryable=False)
        except Exception as e:
            logger.exception("Backend Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

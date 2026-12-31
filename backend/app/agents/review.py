"""Review Agent：代码审查。

读取代码 → Bug/安全/规范/架构检查 → 输出 review_report.md + APPROVE/REQUEST_CHANGES。
"""
from __future__ import annotations
import json
import logging
from pathlib import Path

from app.services.workspace_files import read_sources, write_text
from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.generated_files import WORKSPACE_GUIDE
from app.llm import ChatMessage, LLMProvider, SchemaValidationError, require_json_fields
from app.models import AgentRole, TaskStatus

logger = logging.getLogger("madp.agents.review")
SOURCE_LIMIT = 160_000
TEST_EVIDENCE_FIELDS = ("passed", "failed", "skipped", "total", "exit_code", "report_valid", "smoke_only")

REVIEW_SYSTEM_PROMPT = """你是一个资深代码审查员（Review Agent）。审查代码质量并输出结论。

输出格式要求（严格 JSON，不要输出其他内容）：
{
  "verdict": "APPROVE 或 REQUEST_CHANGES",
  "issues": [
    {"severity": "high/medium/low", "file": "文件路径", "line": "行号或范围", "description": "问题描述", "suggestion": "修复建议"}
  ],
  "summary": "审查总结",
  "report": "完整的 review_report.md 内容（Markdown）"
}

审查维度：
1. Bug 检查（空指针、类型错误、边界条件）
2. 安全检查（SQL 注入、XSS、硬编码密钥）
3. 代码规范（命名、注释、模块化）
4. 架构合理性（分层、耦合度）
5. 潜在性能问题

即使测试全部通过，也要逐项对照原始需求检查实现和测试预期。注意为满足错误断言而截断数据、过滤有效记录或硬编码样例的情况。
对带状态流转的页面，核对每种状态可以使用的操作和刷新后的显示。检查用户要求的按钮是否在不允许的状态下仍会触发写入。
对共享列表的不同写入操作，检查旧读取在新操作完成后才返回的情况。分别追踪迟到的成功和错误，确认不会恢复过期操作按钮、清空最新记录或误报失败。检查请求序号、取消或串行保护是否覆盖所有刷新入口。
对可重复使用的表单，追踪同一页面连续提交两笔不同业务的执行路径。逐一核对 busy、disabled 等状态在写入成功、失败和刷新异常后如何恢复。若只恢复列表行按钮而提交按钮永久被禁用，应阻止交付并说明第二次操作的复现步骤。
逐一核对前端实际发送的请求与后端入参，追踪共享 fetch 包装函数。对接 JSON 接口时，检查 JSON.stringify 后是否设置了 Content-Type: application/json，避免浏览器按 text/plain 提交引起 422。后端测试里的 json= 不能证明网页也传了正确的请求头。
根据用户需求和 README 声明的运行范围评估问题。已确认会导致功能错误、数据损坏或安全问题的缺陷应阻止交付，指出文件、代码依据与触发条件。把风格建议和超出当前需求的功能建议列为非阻断项。明确说明缺少证据或未看到的代码。
summary 用一两句话概括结论。report 重点记载证据、复现方法和未覆盖的边界，避免逐段复制需求和源码。区分实际通过的测试与仅靠代码推断的行为。issues 没有问题时填空数组。
"""


def _review_report(result: object) -> str:
    """Validate before replacing a previous report or granting approval."""
    review = require_json_fields(result, {"required": ["verdict", "summary"]})

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def issue_valid(value):
        # Older providers also return a plain-text issue.
        if not isinstance(value, dict):
            return text(value)
        if not text(value.get("description")):
            return False
        if any(key in value and not isinstance(value[key], str) for key in ("file", "severity", "suggestion")):
            return False
        line = value.get("line", "")
        return isinstance(line, str) or (type(line) is int and line > 0)

    issues = review.get("issues", [])
    report = review.get("report", "")
    if (review["verdict"] not in ("APPROVE", "REQUEST_CHANGES") or not text(review["summary"])
            or not isinstance(report, str) or not isinstance(issues, list) or not all(map(issue_valid, issues))):
        raise SchemaValidationError("模型返回的 JSON 中审查结论、摘要、报告或问题列表格式错误。")
    return report if text(report) else review["summary"]


class ReviewAgent(BaseAgent):
    role = AgentRole.REVIEW
    supports_skills = True

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, ctx: AgentContext) -> AgentResult:
        try:
            sources, omitted = read_sources(Path(ctx.workspace_path), "", SOURCE_LIMIT)
            excerpts = [f"\n=== {name} ===\n{content}\n" for name, content in sources.items()]
            if not excerpts:
                return AgentResult(
                    status=TaskStatus.FAILED,
                    error="未找到源码文件",
                )

            inputs = ctx.input_data or {}
            requirement = inputs.get("requirement", "")
            test_outputs = next((
                parent["output_data"] or {} for parent in inputs.get("upstream_outputs", {}).values()
                if parent["agent_role"] == AgentRole.TEST.value
            ), {})
            evidence = {key: test_outputs[key] for key in TEST_EVIDENCE_FIELDS if key in test_outputs}
            evidence_text = json.dumps(evidence, ensure_ascii=False) if evidence else "缺少可核对的测试统计"
            scope = ", ".join(omitted) or "无"
            messages = [
                self.system_message(ctx, REVIEW_SYSTEM_PROMPT + WORKSPACE_GUIDE),
                ChatMessage(role="user", content=(
                    f"用户需求：{requirement}\n上游 pytest 执行证据：{evidence_text}\n"
                    f"未读取文件：{scope}\n"
                    f"请审查以下文件：\n{''.join(excerpts)}"
                )),
            ]

            schema = {"type": "object", "required": ["verdict", "summary"]}
            result = await self._llm.generate_json(messages, schema=schema, max_tokens=4000)

            report = _review_report(result)
            write_text(Path(ctx.workspace_path), Path("docs/review_report.md"), report)

            verdict = result.get("verdict", "REQUEST_CHANGES")
            if verdict == "APPROVE":
                return AgentResult(
                    status=TaskStatus.SUCCESS,
                    output_data=result,
                )
            else:
                return AgentResult(
                    status=TaskStatus.FAILED,
                    retryable=False,
                    error=f"Review: REQUEST_CHANGES ({len(result.get('issues', []))} issues)",
                    output_data=result,
                )

        except SchemaValidationError as exc:
            return AgentResult(status=TaskStatus.FAILED, error=str(exc))
        except Exception as e:
            logger.exception("Review Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

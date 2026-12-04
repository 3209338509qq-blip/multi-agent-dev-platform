"""Review Agent：代码审查。

读取代码 → Bug/安全/规范/架构检查 → 输出 review_report.md + APPROVE/REQUEST_CHANGES。
"""
from __future__ import annotations
import json
import logging
from pathlib import Path
from typing import Any

from app.agents import AgentContext, AgentResult, BaseAgent
from app.llm import ChatMessage, LLMProvider
from app.models import AgentRole, TaskStatus

logger = logging.getLogger("madp.agents.review")
SOURCE_LIMIT = 160_000
TEST_EVIDENCE_FIELDS = ("passed", "failed", "skipped", "total", "exit_code", "report_valid", "smoke_only")
SOURCE_SUFFIXES = {".py", ".html", ".css", ".js", ".ts", ".tsx", ".md", ".txt"}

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

根据用户需求和 README 声明的运行范围评估问题。已确认会导致功能错误、数据损坏或安全问题的缺陷应阻止交付，指出文件、代码依据与触发条件。把风格建议和超出当前需求的功能建议列为非阻断项。明确说明缺少证据或未看到的代码。
"""


class ReviewAgent(BaseAgent):
    role = AgentRole.REVIEW
    supports_skills = True

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, ctx: AgentContext) -> AgentResult:
        try:
            src_path = Path(ctx.workspace_path) / "src"
            remaining = SOURCE_LIMIT
            excerpts = []
            omitted = []
            for path in sorted(src_path.rglob("*")):
                relative = path.relative_to(src_path)
                if (path.suffix.lower() not in SOURCE_SUFFIXES or path.is_symlink() or not path.is_file()
                        or any(part.startswith(".") or part in {"node_modules", "__pycache__", "dist", "venv"}
                               for part in relative.parts)):
                    continue
                try:
                    with path.open(encoding="utf-8") as source:
                        content = source.read(remaining + 1)
                except (OSError, UnicodeError):
                    omitted.append(relative.as_posix())
                    continue
                if len(content) > remaining:
                    omitted.append(relative.as_posix())
                    continue
                excerpts.append(f"\n=== {relative.as_posix()} ===\n{content}\n")
                remaining -= len(content)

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
                self.system_message(ctx, REVIEW_SYSTEM_PROMPT),
                ChatMessage(role="user", content=(
                    f"用户需求：{requirement}\n上游 pytest 执行证据：{evidence_text}\n"
                    f"未读取文件：{scope}\n"
                    f"请审查以下文件：\n{''.join(excerpts)}"
                )),
            ]

            schema = {"type": "object", "required": ["verdict", "summary"]}
            result = await self._llm.generate_json(messages, schema=schema, max_tokens=4000)

            # 写 review_report.md
            report = result.get("report", result.get("summary", ""))
            if report:
                report_path = Path(ctx.workspace_path) / "docs" / "review_report.md"
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(report, encoding="utf-8")

            verdict = result.get("verdict", "REQUEST_CHANGES")
            if verdict == "APPROVE":
                return AgentResult(
                    status=TaskStatus.SUCCESS,
                    output_data=result,
                )
            else:
                return AgentResult(
                    status=TaskStatus.FAILED,
                    error=f"Review: REQUEST_CHANGES ({len(result.get('issues', []))} issues)",
                    output_data=result,
                )

        except Exception as e:
            logger.exception("Review Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

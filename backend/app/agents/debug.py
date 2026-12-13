"""Debug Agent：读取测试错误 → 分析根因 → 安全修复代码。

输入：测试错误输出 + 相关代码文件（未显式传入时自动安全扫描 src/backend）。
输出：通过 write_generated_files 校验并落盘的修复文件。
"""
from __future__ import annotations
import logging
from pathlib import Path

from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.generated_files import write_generated_files
from app.llm import ChatMessage, LLMProvider
from app.models import AgentRole, TaskStatus

logger = logging.getLogger("madp.agents.debug")
SOURCE_LIMIT = 60_000
SOURCE_SUFFIXES = {".py", ".txt", ".toml", ".cfg", ".ini", ".json", ".yaml", ".yml"}
SKIP_DIRS = {".git", ".agent", ".venv", "venv", "__pycache__", "node_modules", "dist", "build"}

DEBUG_SYSTEM_PROMPT = """你是一个资深调试工程师（Debug Agent）。根据测试失败信息，分析根因并修复代码。

输出格式要求（严格 JSON，不要输出其他内容）：
{
  "root_cause": "根因分析",
  "fixes": [
    {"path": "相对于 src/backend 的文件路径", "content": "修复后的完整文件内容"}
  ],
  "explanation": "修复说明"
}

注意：
- 分析测试错误和 stack trace
- 只输出相对于 src/backend 的安全相对路径（如 app/main.py、tests/test_api.py、requirements.txt）
- 输出修复后的完整文件内容（不是 diff）
- 如果是依赖缺失，在 requirements.txt 中补充
"""


def _collect_backend_sources(workspace_path: Path) -> dict[str, str]:
    backend_dir = workspace_path / "src" / "backend"
    if not backend_dir.is_dir():
        return {}
    sources: dict[str, str] = {}
    remaining = SOURCE_LIMIT
    for path in sorted(backend_dir.rglob("*")):
        rel = path.relative_to(backend_dir)
        if (
            path.is_symlink()
            or not path.is_file()
            or path.suffix.lower() not in SOURCE_SUFFIXES
            or any(part.startswith(".") or part in SKIP_DIRS for part in rel.parts)
        ):
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if len(content) > remaining:
            continue
        sources[rel.as_posix()] = content
        remaining -= len(content)
    return sources


class DebugAgent(BaseAgent):
    role = AgentRole.DEBUG

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, ctx: AgentContext) -> AgentResult:
        try:
            input_data = ctx.input_data or {}
            error_output = str(input_data.get("error_output", ""))
            source_files = input_data.get("source_files")
            if not isinstance(source_files, dict) or not source_files:
                source_files = _collect_backend_sources(Path(ctx.workspace_path))

            source_context = ""
            for path, content in source_files.items():
                source_context += f"\n=== {path} ===\n{str(content)[:6000]}\n"

            messages = [
                ChatMessage(role="system", content=DEBUG_SYSTEM_PROMPT),
                ChatMessage(role="user", content=(
                    f"测试失败信息：\n{error_output[:6000]}\n\n"
                    f"相关源码：\n{source_context}\n\n"
                    f"请分析根因并修复。"
                )),
            ]

            schema = {"type": "object", "required": ["root_cause", "fixes"]}
            result = await self._llm.generate_json(messages, schema=schema, max_tokens=16000)

            fixes_applied = write_generated_files(ctx, result.get("fixes"), subdir="backend")
            for rel_path in fixes_applied:
                logger.info("Applied fix to src/backend/%s", rel_path)

            return AgentResult(
                status=TaskStatus.SUCCESS,
                output_data={
                    "root_cause": result.get("root_cause", ""),
                    "explanation": result.get("explanation", ""),
                    "fixes_applied": fixes_applied,
                },
            )

        except Exception as e:
            logger.exception("Debug Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

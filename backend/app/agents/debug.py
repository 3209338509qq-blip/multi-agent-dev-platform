"""Debug Agent：读取测试错误 → 分析根因 → 安全修复代码。

输入：测试错误输出 + 相关代码文件（未显式传入时自动安全扫描 src/backend）。
输出：通过 write_generated_files 校验并落盘的修复文件。
"""
from __future__ import annotations
import logging
from pathlib import Path

from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.generated_files import SourceConflict, write_generated_files
from app.agents.pytest_paths import shadows_pytest
from app.llm import ChatMessage, LLMProvider
from app.models import AgentRole, TaskStatus
from app.services.workspace_files import read_sources

logger = logging.getLogger("madp.agents.debug")
SOURCE_LIMIT = 60_000
DEBUG_SYSTEM_PROMPT = """你是一个资深调试工程师（Debug Agent）。根据测试失败信息，分析根因并修复代码。

输出格式要求（严格 JSON，不要输出其他内容）：
{
  "root_cause": "根因分析",
  "test_conflict": false,
  "fixes": [
    {"path": "相对于 src/backend 的文件路径", "content": "修复后的完整文件内容"}
  ],
  "explanation": "修复说明"
}

注意：
- 先对照原始需求核算测试预期。如果测试本身与需求冲突，将 test_conflict 设为 true、fixes 设为空数组，说明冲突依据并停止改码
- 不得为通过特定断言而截断结果、过滤有效记录、硬编码样例或更改接口约定
- 分析测试错误和 stack trace
- 只输出相对于 src/backend 的安全相对路径（如 app/main.py、requirements.txt），禁止修改测试、测试配置或跳过断言
- 输出修复后的完整文件内容（不是 diff）
- 如果是依赖缺失，在 requirements.txt 中补充
- 只允许修改已提供的实现源码、补充根目录 requirements.txt，或在已有的 Python 应用包内新增模块。禁止新增顶层模块、包或修改测试运行环境
"""


def _validate_fixes(fixes: object, sources: dict[str, str]) -> None:
    if not isinstance(fixes, list) or not fixes:
        raise ValueError("没有返回修复内容")
    changed = False
    for fix in fixes:
        if not isinstance(fix, dict) or not isinstance(fix.get("path"), str):
            raise ValueError("无效的修复条目")
        name = fix["path"]
        path = Path(name.casefold())
        if (not name or "\\" in name or "\x00" in name or shadows_pytest(name.split("/")[0])
                or any(not p or p.startswith(".") or p in {"tests", "test"} for p in name.casefold().split("/"))
                or path.name.startswith("test_") or path.name.endswith("_test.py")
                or path.name in {"conftest.py", "pytest.py", "sitecustomize.py", "usercustomize.py"}
                or (path.suffix != ".py" and name != "requirements.txt")):
            raise ValueError("自动修复仅允许修改实现代码和依赖清单，不能修改测试")
        if name not in sources and name != "requirements.txt":
            # Only packages visible in the original context can gain a module.
            # A proposed __init__.py in the same batch does not establish a package.
            parent = Path(name).parent
            if parent == Path(".") or (parent / "__init__.py").as_posix() not in sources:
                raise SourceConflict(Path(name), reason="自动修复只能在已知的应用包内新增 Python 模块")
        if fix.get("content") != sources.get(name):
            changed = True
    if not changed:
        raise ValueError("修复未改变源码")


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
                source_files, _ = read_sources(Path(ctx.workspace_path), "backend", SOURCE_LIMIT)

            if len(source_files) > 300 or sum(len(text) for text in source_files.values()) > SOURCE_LIMIT:
                return AgentResult(status=TaskStatus.FAILED, error="修复源码超过上下文上限", retryable=False)
            source_context = ""
            for path, content in source_files.items():
                source_context += f"\n=== {path} ===\n{content}\n"

            messages = [
                ChatMessage(role="system", content=DEBUG_SYSTEM_PROMPT),
                ChatMessage(role="user", content=(
                    f"原始需求（修复必须保留其他行为）：{str(input_data.get('requirement') or '')[:6000]}\n"
                    f"测试失败信息：\n{error_output[:6000]}\n\n"
                    f"相关源码：\n{source_context}\n\n"
                    f"请分析根因并修复。"
                )),
            ]

            schema = {"type": "object", "required": ["root_cause", "fixes"],
                      "properties": {"test_conflict": {"type": "boolean"}}}
            result = await self._llm.generate_json(messages, schema=schema, max_tokens=16000)

            # A conflict must veto even an otherwise valid patch. Older providers
            # that omit this optional field keep the existing repair contract.
            conflict = result.get("test_conflict", False)
            if conflict is not False:
                reason = ("测试预期与原始需求可能存在冲突，请核对测试诊断。"
                          if conflict is True else "模型返回的测试冲突标记无效。")
                # The UI can offer a comparison without publishing model-supplied
                # diagnoses or treating a malformed response as a test conflict.
                marker = {"repair_blocked": "test_conflict"} if conflict is True else None
                return AgentResult(status=TaskStatus.FAILED, output_data=marker,
                                   error=reason + "未修改源码。", retryable=False)
            _validate_fixes(result.get("fixes"), source_files)
            fixes_applied = write_generated_files(ctx, result.get("fixes"), subdir="backend", sources=source_files)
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

        except SourceConflict as exc:
            return AgentResult(status=TaskStatus.FAILED, error=str(exc), retryable=False)
        except Exception as e:
            logger.exception("Debug Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

"""Frontend Agent：前端代码生成。

基于架构设计生成前端代码。
优先生成单文件 HTML（嵌入式 JS/CSS），复杂项目生成 React 代码。
"""
from __future__ import annotations
import json
import logging

from app.agents import AgentContext, AgentResult, BaseAgent
from app.agents.generated_files import SourceConflict, generation_guide, iteration_context, write_generated_files
from app.llm import ChatMessage, LLMProvider
from app.models import AgentRole, TaskStatus

logger = logging.getLogger("madp.agents.frontend")

FRONTEND_SYSTEM_PROMPT = """你是一个资深前端工程师（Frontend Agent）。基于架构设计，生成前端代码。

输出格式要求（严格 JSON，不要输出其他内容）：
{
  "files": [
    {"path": "index.html", "content": "完整的 HTML（含嵌入式 CSS 和 JS）"}
  ]
}

技术约束：
- 单文件 HTML 的路径必须是 index.html（含嵌入式 CSS/JS），不可放入 static/ 子目录
- CSS 使用内联样式或 <style> 标签
- JS 使用原生 fetch 调用后端 API（/api/xxx）
- 将 JSON 写入封装为共享函数，fetch 的选项要同时传 headers: {'Content-Type':'application/json'} 和 body: JSON.stringify(data)。仅传字符串会被浏览器标为 text/plain，FastAPI 可能返回 422。没有请求体时省略 body，FormData 的类型交给浏览器处理
- 直接返回数组的查询，用 Array.isArray 核对响应后直接遍历。仅当数组为空时显示无数据。返回结构不符时明确提示，不能将字段缺失显示成空列表
- 响应式设计（支持手机和电脑）
- 所有 API 调用处理错误状态
- 动态文本用 textContent 等安全方式展示。数据变动后刷新当前筛选下的列表，避免过期请求覆盖最新结果
- 同一列表的首次读取、手动刷新和不同表单写入后的刷新共用请求序号。只有最新请求能渲染、报错、清空列表或恢复行按钮。也可从写入到刷新结束串行处理所有相关操作。只禁用本次点击的按钮无法防止其他表单触发乱序刷新
- 写入失败时保留可见错误，直到用户发起下一次操作。后台列表或详情刷新成功时不要清除写入失败的提示
- 对表单和动态新增行，保持标签与输入框关联。把接口返回的字段校验错误转成人能读懂的中文提示，勿将错误对象或响应正文直接展示
- 保留后端返回的业务错误信息。仅在 fetch 本身失败时提示网络错误。用户快速切换筛选时，以最后一次选择为准
- 显式查询 DOM 元素，不使用 id 作为全局变量。共享写入函数用 async/await，提交期间用 busy 防重，在 finally 中释放。若临时禁用提交按钮，finally 中必须恢复原按钮或按最新表单状态重新计算。列表重绘不会恢复表单区的按钮
- 检查连续提交：同一页面不刷新，用同一个表单依次创建两条不同记录、连续办理多笔业务。成功、业务冲突、网络异常、响应解析失败和列表重载失败后均可继续操作。写入成功但刷新失败时仅提示重新加载列表，不要自动重发写请求
- 不要静默刷新用户填写的版本号。区分业务冲突、网络故障和格式错误，保留失败的输入供核对。列表数值应紧邻名称，空错误提示不占位
- 遵守用户指定的字段、控件和状态文案。窄屏下允许长编号、日期和按钮换行，设置网格项 min-width:0
- 有状态单据根据每行最新状态决定可用操作。仅创建该状态允许的动作按钮，刷新后移除不再可用的按钮。接口支持幂等重试不代表界面应允许反复操作
- 单页应用复用请求、表单和列表渲染函数，样式使用共享类。按用户指定的顺序、单位和格式逐条展示数据，值为 0 也要显示
- 单文件尽量保持在 9000 个字符以内，优先省去装饰、冗长注释和重复代码。保留全部功能和可读的缩进，输出完文件立即闭合 JSON
- 不要使用 CDN 依赖（离线可运行）
- 如果项目确实复杂（如需要多页面路由），才使用 React+Vite
"""


class FrontendAgent(BaseAgent):
    role = AgentRole.FRONTEND
    supports_skills = True

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, ctx: AgentContext) -> AgentResult:
        try:
            arch_data = ctx.input_data or {}
            context, sources = iteration_context(ctx)
            instruction = (
                "请返回需要修改的完整文件。" if sources.get("index.html", "").strip() else
                "确保根目录有非空的 index.html。若入口已被省略，请保留原文件。单页项目无需生成 README。"
            )
            messages = [
                self.system_message(ctx, FRONTEND_SYSTEM_PROMPT + generation_guide(ctx)),
                ChatMessage(role="user", content=(
                    f"项目名称：{arch_data.get('project_name', 'unknown')}\n"
                    f"用户需求：{arch_data.get('requirement', '')}\n"
                    f"任务说明：{ctx.description}\n"
                    f"API 设计：{json.dumps(arch_data.get('api_design', []), ensure_ascii=False)}\n"
                    f"数据库模型：{json.dumps(arch_data.get('database_schema', []), ensure_ascii=False)[:2000]}\n\n"
                    f"{context}{instruction}"
                )),
            ]

            schema = {"type": "object", "required": ["files"]}
            result = await self._llm.generate_json(messages, schema=schema, max_tokens=6000)

            files_written = write_generated_files(ctx, result.get("files"), sources=sources)

            return AgentResult(
                status=TaskStatus.SUCCESS,
                output_data={"files_written": files_written, "summary": result.get("summary", "")},
            )

        except SourceConflict as exc:
            return AgentResult(status=TaskStatus.FAILED, error=str(exc), retryable=False)
        except Exception as e:
            logger.exception("Frontend Agent failed")
            return AgentResult(status=TaskStatus.FAILED, error=str(e))

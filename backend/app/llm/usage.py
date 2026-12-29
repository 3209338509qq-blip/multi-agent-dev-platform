"""按调用链累计 LLM token 用量。

Agent 只拿到 generate_json 的解析结果，看不到 usage；Provider 在每次调用后
写入当前上下文的计量器，编排器在一次 AgentRun 前后读取，Agent 无需改签名。
"""
from __future__ import annotations
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator

from app.llm import LLMResponse


@dataclass
class RunBudget:
    limit: int
    used: int = 0
    estimated: int = 0


@dataclass
class UsageMeter:
    budget: RunBudget
    permanent_failure: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0
    model: str | None = None

    # Providers may report a total without a breakdown. Never guess the split.
    unsplit_tokens: int = 0
    # Other attempts may share this budget. A before/after delta would include
    # their calls, so retain each estimate on the originating meter as well.
    estimated_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens + self.unsplit_tokens


_current: ContextVar[UsageMeter | None] = ContextVar("madp_llm_usage", default=None)


@contextmanager
def track_usage(budget: RunBudget) -> Iterator[UsageMeter]:
    """在 with 块内的 LLM 调用计入新的计量器；嵌套时内层不计入外层。"""
    meter = UsageMeter(budget)
    token = _current.set(meter)
    try:
        yield meter
    finally:
        _current.reset(token)


def record_usage(response: LLMResponse) -> None:
    meter = _current.get()
    if meter is None:
        return
    prompt = max(0, int(response.prompt_tokens or 0))
    completion = max(0, int(response.completion_tokens or 0))
    meter.prompt_tokens += prompt
    meter.completion_tokens += completion
    total = max(int(response.total_tokens or 0), prompt + completion)
    meter.unsplit_tokens += total - prompt - completion
    meter.budget.used += total
    meter.calls += 1
    meter.model = response.model or meter.model


def charge_estimate(tokens: int) -> None:
    """Apply a local estimate only to the budget, never to billed usage."""
    meter = _current.get()
    if meter is not None:
        meter.estimated_tokens += tokens
        meter.budget.used += tokens
        meter.budget.estimated += tokens


def check_budget() -> None:
    meter = _current.get()
    if meter and 0 < meter.budget.limit <= meter.budget.used:
        meter.permanent_failure = True
        raise RuntimeError(f"本次运行已达到 Token 预算（{meter.budget.used}/{meter.budget.limit}），已停止新的模型请求")


def mark_permanent_failure() -> None:
    meter = _current.get()
    if meter:
        meter.permanent_failure = True

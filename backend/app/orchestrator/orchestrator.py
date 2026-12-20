"""自研异步编排引擎（Phase 2 核心）。

职责：
- 从数据库构建 DAG，驱动 Scheduler 调度
- 管理 WorkerPool（asyncio 并发）
- 处理任务结果：成功→检查下游就绪；失败→重试/级联 BLOCKED
- 事件广播（所有状态变更通过 EventBus 可观测）
- 项目取消（级联取消所有未终态任务）

架构：
  Orchestrator
    ├─ Scheduler     （DAG 依赖解析 + 状态追踪）
    ├─ WorkerPool    （asyncio.Queue + Worker 协程）
    ├─ EventBus      （事件广播 + DB 持久化）
    ├─ MemoryService （三层记忆）
    └─ AgentRegistry （角色→Agent 实现映射）
"""
from __future__ import annotations
import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import AgentContext, AgentResult, BaseAgent
import app.database as _db_module  # 用模块引用确保 patch 可见
from app.llm.usage import RunBudget, track_usage
from app.models import (
    ACTIVE_PROJECT_STATUSES, AgentRole, AgentRun, Project, ProjectStatus, RunStatus,
    Task, TaskDependency, TaskStatus, uuid_str,
)
from app.orchestrator.scheduler import Scheduler
from app.orchestrator.state_machine import TaskStateMachine
from app.orchestrator.task_plan import validate_task_plan
from app.services.event_bus import EventBus, Event as BusEvent
from app.services.event_types import *
from app.services.memory import MemoryService
from app.services import artifacts
from app.skills import active_skills

logger = logging.getLogger("madp.orchestrator")


class AgentRegistry:
    """Agent 注册表：角色 → Agent 实例映射。

    Phase 4-7 逐个注册真实 Agent；Phase 2 测试通过外部注入 ScriptedAgent。
    """
    def __init__(self) -> None:
        self._agents: dict[AgentRole, BaseAgent] = {}

    def register(self, agent: BaseAgent) -> None:
        self._agents[agent.role] = agent

    def get(self, role: AgentRole) -> BaseAgent | None:
        return self._agents.get(role)


class Orchestrator:
    """自研异步编排引擎。

    用法：
        orch = Orchestrator(project_id, registry, event_bus, memory, settings)
        await orch.run()   # 阻塞到项目完成/失败/取消
        await orch.cancel()  # 从外部取消
    """

    def __init__(
        self,
        project_id: str,
        registry: AgentRegistry,
        event_bus: EventBus,
        memory: MemoryService,
        settings: Any,
    ) -> None:
        self._project_id = project_id
        self._registry = registry
        self._event_bus = event_bus
        self._memory = memory
        self._settings = settings
        self._scheduler = Scheduler()
        self._budget = RunBudget(settings.project_token_budget)
        self._retry_timers: dict[str, asyncio.Task] = {}
        self._cancel_event = asyncio.Event()
        self._task_queue: asyncio.Queue[str] = asyncio.Queue()
        self._pending_results: dict[str, asyncio.Future[AgentResult]] = {}
        self._debug_rounds: dict[str, int] = {}
        self._retained_roles: set[AgentRole] = set()
        self._tested_revision: str | None = None
        self._retest_reason: str | None = None
        self._debug_task: asyncio.Task[AgentResult] | None = None

    async def run(self) -> ProjectStatus:
        """运行任务图，并在写入项目终态前等待 Worker 退出。"""
        workers = []
        cancel_waiter = asyncio.create_task(self._cancel_event.wait())
        failure = None
        try:
            tasks = await self._load_tasks()
            if not tasks:
                raise RuntimeError("project has no tasks")
            if self._settings.max_parallel_tasks < 1:
                raise RuntimeError("max_parallel_tasks must be positive")

            # 旧版本可能在保存 PM 成功后、创建下游任务前退出。
            if len(tasks) == 1:
                pm = tasks[0]
                if pm.agent_role == AgentRole.PM and pm.status == TaskStatus.SUCCESS:
                    if (pm.output_data or {}).get("tasks"):
                        await self._create_downstream_tasks(pm.id, pm.output_data)
                        tasks = await self._load_tasks()

            tasks = await self._check_retained_tests(tasks)
            self._retained_roles = {t.agent_role for t in tasks if t.status == TaskStatus.SUCCESS}
            self._scheduler.build(tasks)
            if not self._cancel_event.is_set():
                self._memory.set_project_memory(self._project_id, "status", "running")
                await self._event_bus.emit(BusEvent(
                    type=PROJECT_STARTED, project_id=self._project_id,
                    payload={"task_count": len(tasks), "run_tokens": 0, "token_budget": self._budget.limit},
                ))
                tester = self._registry.get(AgentRole.TEST)
                if tester and any(t.agent_role in (AgentRole.PM, AgentRole.TEST) and t.status == TaskStatus.PENDING
                                  for t in tasks):
                    await tester.preflight()
                workers = [
                    asyncio.create_task(self._worker(i), name=f"worker-{i}")
                    for i in range(self._settings.max_parallel_tasks)
                ]
                self._enqueue_ready_tasks()

            while not self._scheduler.is_terminal() and not self._cancel_event.is_set():
                if not self._pending_results and not self._retry_timers:
                    raise RuntimeError("no runnable tasks remain")
                done, _ = await asyncio.wait(
                    [cancel_waiter, *self._pending_results.values(), *self._retry_timers.values()],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_waiter in done:
                    break

                for task_id, timer in list(self._retry_timers.items()):
                    if timer in done:
                        del self._retry_timers[task_id]
                        self._enqueue_task(task_id)

                for task_id, future in list(self._pending_results.items()):
                    if future in done and not self._cancel_event.is_set():
                        del self._pending_results[task_id]
                        await self._process_result(task_id, future.result())
        except asyncio.CancelledError:
            self._cancel_event.set()
        except Exception as exc:
            logger.exception("Project %s failed", self._project_id)
            failure = str(exc)
        finally:
            cancel_waiter.cancel()
            workers.extend(self._retry_timers.values())
            for worker in workers:
                worker.cancel()
            await asyncio.gather(cancel_waiter, *workers, return_exceptions=True)

        return await self._finalize(failure)

    async def cancel(self) -> None:
        """通知调度循环停止，并由 run() 收回 Worker 和持久化终态。"""
        self._cancel_event.set()
        if self._debug_task is not None:
            self._debug_task.cancel()

    def _enqueue_ready_tasks(self) -> None:
        for task_id in self._scheduler.ready_tasks():
            self._enqueue_task(task_id)

    def _enqueue_task(self, task_id: str) -> None:
        self._pending_results[task_id] = asyncio.get_running_loop().create_future()
        self._scheduler.mark_running(task_id)
        self._task_queue.put_nowait(task_id)

    async def _worker(self, worker_id: int) -> None:
        """Worker 协程：从队列拉取任务 id → 执行 Agent → 回报结果。"""
        while True:
            task_id = await self._task_queue.get()
            if self._cancel_event.is_set():
                return
            try:
                result = await self._execute_task(task_id)
            except Exception as exc:
                logger.exception("Worker %d: task %s crashed", worker_id, task_id)
                result = AgentResult(status=TaskStatus.FAILED, error=str(exc))

            # 设置结果（唤醒主循环）
            if task_id in self._pending_results:
                self._pending_results[task_id].set_result(result)

    async def _execute_task(self, task_id: str) -> AgentResult:
        """执行单个任务：查 DB → 构建上下文 → 调用 Agent → 记录运行。"""
        t0 = time.monotonic()

        async with _db_module.async_session_factory() as db:
            task = await db.get(Task, task_id)
            if not task:
                return AgentResult(status=TaskStatus.FAILED, error="task not found")

            role = task.agent_role if isinstance(task.agent_role, AgentRole) else AgentRole(task.agent_role)
            agent = self._registry.get(role)
            if not agent:
                return AgentResult(status=TaskStatus.FAILED, error=f"no agent for role {role.value}")

            project = await db.get(Project, self._project_id)
            parents = list(await db.scalars(
                select(Task).join(TaskDependency, Task.id == TaskDependency.depends_on_id)
                .where(TaskDependency.task_id == task_id).order_by(Task.id)
            ))
            input_role = {
                AgentRole.ARCHITECT: AgentRole.PM,
                AgentRole.BACKEND: AgentRole.ARCHITECT,
                AgentRole.FRONTEND: AgentRole.ARCHITECT,
            }.get(role)
            upstream = next((parent for parent in parents if parent.agent_role == input_role), None)
            inherited = (upstream.output_data or {}) if upstream is not None else {}

            config = project.config or {}
            skills = active_skills(config.get("skill_ids"), role) if agent.supports_skills else ()
            # 构建执行上下文
            ctx = AgentContext(
                task_id=task.id,
                project_id=self._project_id,
                agent_role=role,
                title=task.title,
                description=task.description,
                input_data={
                    **(task.input_data or {}), **inherited,
                    "project_name": project.name,
                    "requirement": project.requirement,
                    "upstream_outputs": {
                        parent.id: {"agent_role": parent.agent_role.value, "output_data": parent.output_data}
                        for parent in parents
                    },
                },
                workspace_path=self._memory._workspace_root / "projects" / self._project_id,
                project_memory=self._memory.get_project_memory(self._project_id),
                agent_memory=self._memory.get_agent_memory(self._project_id, role.value),
                task_memory=self._memory.get_task_memory(self._project_id, task.id),
                config=config,
                skills=skills,
                tested_revision=self._tested_revision if role == AgentRole.GIT else None,
            )

            stage = {
                AgentRole.BACKEND: ProjectStatus.CODING,
                AgentRole.FRONTEND: ProjectStatus.CODING,
                AgentRole.TEST: ProjectStatus.TESTING,
                AgentRole.REVIEW: ProjectStatus.REVIEWING,
                AgentRole.GIT: ProjectStatus.REVIEWING,
            }.get(role, ProjectStatus.ARCHITECTING)
            if project.status in ACTIVE_PROJECT_STATUSES:
                project.status = stage
            task.status = TaskStatus.RUNNING
            task.started_at = datetime.now(timezone.utc)
            task.finished_at = None

            # 创建 AgentRun 记录
            run_record = AgentRun(
                task_id=task.id,
                agent_role=role,
                project_id=self._project_id,
                status=RunStatus.RUNNING,
                started_at=datetime.now(timezone.utc),
            )
            db.add(run_record)
            await db.flush()
            run_id = run_record.id
            await db.commit()

        await self._event_bus.emit(BusEvent(
            type=TASK_STARTED, project_id=self._project_id, task_id=task_id,
        ))
        await self._event_bus.emit(BusEvent(
            type=AGENT_STARTED, project_id=self._project_id,
            task_id=task_id, run_id=run_id,
            payload={"role": role.value, "skill_ids": [skill.name for skill in ctx.skills]},
        ))

        result, run_status = await self._invoke_agent(agent, ctx)
        duration_ms = int((time.monotonic() - t0) * 1000)
        result.duration_ms = duration_ms

        # 更新 AgentRun 记录
        async with _db_module.async_session_factory() as db:
            await db.execute(
                update(AgentRun).where(AgentRun.id == run_id).values(
                    status=run_status,
                    prompt_tokens=result.prompt_tokens,
                    completion_tokens=result.completion_tokens,
                    duration_ms=duration_ms,
                    model=result.model,
                    error=result.error,
                    finished_at=datetime.now(timezone.utc),
                )
            )
            await db.commit()

        # 写入 Agent Memory
        self._memory.append_agent_memory(self._project_id, role.value, {
            "task_id": task_id,
            "status": result.status.value,
            "duration_ms": duration_ms,
            "error": result.error,
            "ts": datetime.now(timezone.utc).isoformat(),
        })

        # 广播 Agent 完成/失败
        await self._event_bus.emit(BusEvent(
            type=AGENT_COMPLETED if result.status == TaskStatus.SUCCESS else AGENT_FAILED,
            project_id=self._project_id, task_id=task_id, run_id=run_id,
            payload={"role": role.value, "status": result.status.value, "duration_ms": duration_ms,
                     "total_tokens": result.total_tokens,
                     "prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
                     "run_tokens": self._budget.used, "estimated_tokens": self._budget.estimated, "token_budget": self._budget.limit},
        ))

        return result

    async def _source_revision(self) -> str:
        return await asyncio.to_thread(
            artifacts.workspace_revision, self._memory._workspace_root, self._project_id,
        )

    async def _check_retained_tests(self, tasks: list[Task]) -> list[Task]:
        test = next((t for t in tasks if t.agent_role == AgentRole.TEST and t.status == TaskStatus.SUCCESS), None)
        if test is None:
            return tasks
        previous = (test.output_data or {}).get("source_revision")
        if previous and previous == await self._source_revision():
            tester = self._registry.get(AgentRole.TEST)
            if tester and await tester.can_reuse_result(test.output_data):
                self._tested_revision = previous
                return tasks
            self._retest_reason = "environment_changed"
        else:
            self._retest_reason = "source_changed" if previous else "missing_revision"

        # The coding agents must not regenerate the user's edits. Only invalidate validation and Git.
        async with _db_module.async_session_factory() as db:
            await db.execute(update(Task).where(
                Task.project_id == self._project_id,
                Task.agent_role.in_([AgentRole.TEST, AgentRole.REVIEW, AgentRole.GIT]),
            ).values(status=TaskStatus.PENDING, retry_count=0, started_at=None, finished_at=None,
                     output_data=None, error=None))
            await db.commit()
        return await self._load_tasks()

    async def _run_checked(self, agent: BaseAgent, ctx: AgentContext) -> AgentResult:
        role = ctx.agent_role
        if role not in (AgentRole.TEST, AgentRole.REVIEW, AgentRole.GIT):
            return await agent.run(ctx)
        expected = self._tested_revision
        if role == AgentRole.TEST:
            expected = await self._source_revision()
        elif expected and await self._source_revision() != expected:
            return AgentResult(TaskStatus.FAILED, error="测试后源码已变化，请重新运行以复测。", retryable=False)

        result = await agent.run(ctx)
        if role in (AgentRole.TEST, AgentRole.REVIEW) and expected and await self._source_revision() != expected:
            return AgentResult(TaskStatus.FAILED, error="验证期间源码已变化，请重新运行以复测。", retryable=False)
        if role == AgentRole.TEST and result.status == TaskStatus.SUCCESS:
            self._tested_revision = expected
            result.output_data = {**(result.output_data or {}), "source_revision": expected}
        return result

    async def _invoke_agent(self, agent: BaseAgent, ctx: AgentContext) -> tuple[AgentResult, RunStatus]:
        """常规执行和自动修复共享同一个运行预算、计时和错误分类。"""
        run_status = RunStatus.FAILED
        try:
            with track_usage(self._budget) as usage:
                result = await asyncio.wait_for(
                    self._run_checked(agent, ctx), timeout=self._settings.agent_timeout_seconds
                )
            if result.status == TaskStatus.SUCCESS:
                if ctx.agent_role == AgentRole.PM and result.output_data and "tasks" in result.output_data:
                    result.output_data = {
                        **result.output_data,
                        "tasks": validate_task_plan(result.output_data["tasks"]),
                    }
                run_status = RunStatus.SUCCESS
        except asyncio.TimeoutError:
            run_status = RunStatus.TIMEOUT
            result = AgentResult(status=TaskStatus.FAILED, error="agent timeout")
        except Exception as exc:
            logger.exception("Agent %s crashed on task %s", ctx.agent_role.value, ctx.task_id)
            result = AgentResult(status=TaskStatus.FAILED, error=str(exc))

        if usage.calls:
            result.prompt_tokens = usage.prompt_tokens
            result.completion_tokens = usage.completion_tokens
            result.model = usage.model
            result.total_tokens = usage.total_tokens
        else:
            # Custom providers may return usage directly without calling record_usage.
            result.total_tokens = max(result.total_tokens, max(0, result.prompt_tokens) + max(0, result.completion_tokens))
            self._budget.used += result.total_tokens
        if usage.permanent_failure:
            result.retryable = False
        return result, run_status

    async def _process_result(self, task_id: str, result: AgentResult) -> None:
        """提交任务结果后再广播，避免在 SQLite 写事务内等待另一条写连接。"""
        now = datetime.now(timezone.utc)
        previous = self._scheduler.get_status(task_id)
        if result.status == TaskStatus.SUCCESS:
            TaskStateMachine.transition(previous, TaskStatus.SUCCESS, task_id)
            async with _db_module.async_session_factory() as db:
                task = await db.get(Task, task_id)
                task.status = TaskStatus.SUCCESS
                task.output_data = result.output_data
                task.error = None
                task.finished_at = now
                is_pm = task.agent_role == AgentRole.PM and bool(result.output_data)
                if is_pm:
                    await self._insert_downstream_tasks(db, task_id, result.output_data)
                await db.commit()

            self._scheduler.mark_success(task_id)
            if is_pm:
                self._save_pm_output(result.output_data)
                self._scheduler.build(await self._load_tasks())
                for pending_id in self._pending_results:
                    self._scheduler.mark_running(pending_id)

            await self._event_bus.emit(BusEvent(
                type=TASK_COMPLETED, project_id=self._project_id, task_id=task_id,
                payload={"output_keys": list((result.output_data or {}).keys())},
            ))
            if not self._cancel_event.is_set():
                self._enqueue_ready_tasks()
            return

        TaskStateMachine.transition(previous, TaskStatus.FAILED, task_id)
        debug_agent = self._registry.get(AgentRole.DEBUG)
        debug_max_rounds = getattr(self._settings, "debug_max_rounds", 0)
        can_debug = False
        async with _db_module.async_session_factory() as db:
            task = await db.get(Task, task_id)
            task.error = result.error
            task.output_data = result.output_data
            can_debug = (
                task.agent_role == AgentRole.TEST
                and result.retryable
                and (result.output_data or {}).get("phase") not in {"environment", "install"}
                and debug_agent is not None
                and debug_max_rounds > 0
                and self._debug_rounds.get(task_id, 0) < debug_max_rounds
                and not self._cancel_event.is_set()
            )
            # 已完成最后一次复测后，不在同一份代码上继续消耗通用重试次数。
            retry = (not can_debug and task_id not in self._debug_rounds
                     and result.retryable and task.retry_count < task.max_retries)
            if can_debug or retry:
                TaskStateMachine.transition(TaskStatus.FAILED, TaskStatus.RETRYING, task_id)
                self._scheduler.mark_retrying(task_id)
                task.status = TaskStatus.RETRYING
                if retry:
                    task.retry_count += 1
                retry_count_val = task.retry_count
            else:
                blocked = self._scheduler.mark_failed(task_id)
                task.status = TaskStatus.FAILED
                task.finished_at = now
                if blocked:
                    await db.execute(
                        update(Task).where(Task.id.in_(blocked)).values(
                            status=TaskStatus.BLOCKED, finished_at=now,
                        )
                    )
            await db.commit()

        if can_debug and debug_agent is not None:
            debug_round = self._debug_rounds.get(task_id, 0) + 1
            self._debug_rounds[task_id] = debug_round
            await self._event_bus.emit(BusEvent(
                type=TASK_RETRYING, project_id=self._project_id, task_id=task_id,
                payload={"debug_round": debug_round, "error": result.error},
            ))
            if self._cancel_event.is_set():
                return
            self._debug_task = asyncio.create_task(self._run_debug_round(task_id, debug_agent, result, debug_round))
            try:
                repair = await self._debug_task
            finally:
                self._debug_task = None
            if repair.status == TaskStatus.SUCCESS and not self._cancel_event.is_set():
                self._enqueue_task(task_id)
                return
            if self._cancel_event.is_set():
                return
            result.error = f"{result.error or '测试未通过'}。自动修复失败：{repair.error or '未生成可用补丁'}"
            now = datetime.now(timezone.utc)
            TaskStateMachine.transition(TaskStatus.RETRYING, TaskStatus.FAILED, task_id)
            blocked = self._scheduler.mark_failed(task_id)
            async with _db_module.async_session_factory() as db:
                task = await db.get(Task, task_id)
                task.status = TaskStatus.FAILED
                task.error = result.error
                task.finished_at = now
                if blocked:
                    await db.execute(
                        update(Task).where(Task.id.in_(blocked)).values(
                            status=TaskStatus.BLOCKED, finished_at=now,
                        )
                    )
                await db.commit()
            for blocked_id in blocked:
                await self._event_bus.emit(BusEvent(
                    type=TASK_BLOCKED, project_id=self._project_id, task_id=blocked_id,
                    payload={"blocked_by": task_id},
                ))
            await self._event_bus.emit(BusEvent(
                type=TASK_FAILED, project_id=self._project_id, task_id=task_id,
                payload={"error": result.error, "debug_rounds": debug_round},
            ))
            return

        if retry:
            await self._event_bus.emit(BusEvent(
                type=TASK_RETRYING, project_id=self._project_id, task_id=task_id,
                payload={"retry_count": retry_count_val, "error": result.error},
            ))
            delay = min(2 ** (retry_count_val - 1), 30)
            self._retry_timers[task_id] = asyncio.create_task(asyncio.sleep(delay))
            return

        for blocked_id in blocked:
            await self._event_bus.emit(BusEvent(
                type=TASK_BLOCKED, project_id=self._project_id, task_id=blocked_id,
                payload={"blocked_by": task_id},
            ))
        await self._event_bus.emit(BusEvent(
            type=TASK_FAILED, project_id=self._project_id, task_id=task_id,
            payload={"error": result.error},
        ))

    async def _run_debug_round(
        self, task_id: str, debug_agent: BaseAgent, failed_result: AgentResult, debug_round: int,
    ) -> AgentResult:
        """在 TestAgent 失败后运行一轮 DebugAgent 自动修复并记录运行与事件。"""
        t0 = time.monotonic()
        async with _db_module.async_session_factory() as db:
            project = await db.get(Project, self._project_id)
            run_record = AgentRun(
                task_id=task_id,
                agent_role=AgentRole.DEBUG,
                project_id=self._project_id,
                status=RunStatus.RUNNING,
                started_at=datetime.now(timezone.utc),
            )
            db.add(run_record)
            await db.flush()
            run_id = run_record.id
            await db.commit()

        await self._event_bus.emit(BusEvent(
            type=AGENT_STARTED, project_id=self._project_id, task_id=task_id, run_id=run_id,
            payload={"role": AgentRole.DEBUG.value, "debug_round": debug_round},
        ))

        error_output = (failed_result.output_data or {}).get("output") or failed_result.error or ""
        debug_ctx = AgentContext(
            task_id=task_id,
            project_id=self._project_id,
            agent_role=AgentRole.DEBUG,
            title=f"自动调试修复（第 {debug_round} 轮）",
            description=f"根据测试失败输出修复后端代码（第 {debug_round} 轮）",
            input_data={
                "error_output": error_output,
                "project_name": project.name if project else "",
                "requirement": project.requirement if project else "",
                "debug_round": debug_round,
            },
            workspace_path=self._memory._workspace_root / "projects" / self._project_id,
            project_memory=self._memory.get_project_memory(self._project_id),
            agent_memory=self._memory.get_agent_memory(self._project_id, AgentRole.DEBUG.value),
            task_memory=self._memory.get_task_memory(self._project_id, task_id),
            config=(project.config or {}) if project else {},
        )

        debug_result, run_status = await self._invoke_agent(debug_agent, debug_ctx)
        duration_ms = int((time.monotonic() - t0) * 1000)
        async with _db_module.async_session_factory() as db:
            await db.execute(
                update(AgentRun).where(AgentRun.id == run_id).values(
                    status=run_status,
                    prompt_tokens=debug_result.prompt_tokens,
                    completion_tokens=debug_result.completion_tokens,
                    duration_ms=duration_ms,
                    model=debug_result.model,
                    error=debug_result.error,
                    finished_at=datetime.now(timezone.utc),
                )
            )
            await db.commit()

        self._memory.append_agent_memory(self._project_id, AgentRole.DEBUG.value, {
            "task_id": task_id,
            "debug_round": debug_round,
            "status": debug_result.status.value,
            "duration_ms": duration_ms,
            "error": debug_result.error,
            "ts": datetime.now(timezone.utc).isoformat(),
        })
        await self._event_bus.emit(BusEvent(
            type=AGENT_COMPLETED if debug_result.status == TaskStatus.SUCCESS else AGENT_FAILED,
            project_id=self._project_id, task_id=task_id, run_id=run_id,
            payload={
                "role": AgentRole.DEBUG.value, "debug_round": debug_round, "duration_ms": duration_ms,
                "prompt_tokens": debug_result.prompt_tokens, "completion_tokens": debug_result.completion_tokens,
                "run_tokens": self._budget.used, "estimated_tokens": self._budget.estimated, "token_budget": self._budget.limit,
                "error": debug_result.error, "total_tokens": debug_result.total_tokens,
                "fixes_applied": (debug_result.output_data or {}).get("fixes_applied", []),
            },
        ))
        return debug_result

    async def _finalize(self, failure: str | None) -> ProjectStatus:
        cancelled = self._cancel_event.is_set()
        if cancelled:
            status = ProjectStatus.CANCELLED
            event_type = PROJECT_CANCELLED
        elif failure is not None or self._scheduler.has_failures():
            status = ProjectStatus.FAILED
            event_type = PROJECT_FAILED
        else:
            status = ProjectStatus.COMPLETED
            event_type = PROJECT_COMPLETED

        now = datetime.now(timezone.utc)
        async with self._event_bus.transaction() as (db, events):
            updated = await db.scalar(
                update(Project).where(
                    Project.id == self._project_id,
                    Project.status.in_((ProjectStatus.PLANNING, *ACTIVE_PROJECT_STATUSES)),
                ).values(status=status, updated_at=now).returning(Project.id)
            )
            if updated is None:
                project = await db.get(Project, self._project_id)
                if project is None:
                    raise ValueError(f"project {self._project_id} does not exist")
                return project.status

            unfinished = await db.execute(
                update(Task).where(
                    Task.project_id == self._project_id,
                    Task.status.in_([TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.RETRYING]),
                ).values(
                    status=TaskStatus.CANCELLED if cancelled else TaskStatus.BLOCKED,
                    finished_at=now,
                    error=failure,
                ).returning(Task.id)
            )
            unfinished_ids = list(unfinished.scalars())
            await db.execute(
                update(AgentRun).where(
                    AgentRun.project_id == self._project_id, AgentRun.status == RunStatus.RUNNING,
                ).values(
                    status=RunStatus.CANCELLED if cancelled else RunStatus.FAILED,
                    finished_at=now,
                    error=failure,
                )
            )
            events.extend(BusEvent(
                type=TASK_CANCELLED if cancelled else TASK_BLOCKED, ts=now,
                project_id=self._project_id, task_id=task_id,
            ) for task_id in unfinished_ids)
            payload = {
                "final_status": status.value,
                "run_tokens": self._budget.used, "estimated_tokens": self._budget.estimated,
                "token_budget": self._budget.limit,
                "delivery": await self._delivery_summary(db),
            }
            if failure is not None:
                payload["reason"] = failure
            events.append(BusEvent(
                type=event_type, project_id=self._project_id, ts=now, payload=payload,
            ))
        try:
            self._memory.set_project_memory(self._project_id, "final_status", status.value)
        except OSError:
            logger.exception("Could not write final status to workspace for %s", self._project_id)
        return status

    async def _delivery_summary(self, db: AsyncSession) -> dict[str, Any]:
        """Freeze the evidence at termination before a later iteration resets task outputs."""
        config = await db.scalar(select(Project.config).where(Project.id == self._project_id))
        iterations = (config or {}).get("iterations")
        summary = {
            "iteration": len(iterations) if isinstance(iterations, list) else 0,
            "repairs": sum(self._debug_rounds.values()),
            **({"retest_reason": self._retest_reason} if self._retest_reason else {}),
        }
        results = await db.execute(
            select(Task.agent_role, Task.status, Task.output_data, Task.error).where(
                Task.project_id == self._project_id,
            ).order_by(Task.created_at)
        )
        for role, status, output, error in results:
            if status == TaskStatus.FAILED and error:
                summary.setdefault("failure", error[:500])
            if role == AgentRole.TEST:
                data = output if isinstance(output, dict) else {}
                keys = ("passed", "failed", "total", "skipped", "smoke_only", "sandbox",
                        "report_valid", "phase", "exit_code", "image_id")
                summary["tests"] = {
                    **{key: data[key] for key in keys if key in data},
                    "status": status.value, "reused": role in self._retained_roles,
                }
            elif not isinstance(output, dict):
                continue
            elif role == AgentRole.REVIEW:
                summary["verdict"] = output.get("verdict")
                summary["review_reused"] = role in self._retained_roles
            elif role == AgentRole.GIT and status == TaskStatus.SUCCESS:
                summary["commit"] = output.get("hash") or output.get("head")
                summary["files"] = output.get("changed_files")
        return summary

    async def _create_downstream_tasks(self, pm_task_id: str, pm_output: dict) -> None:
        # 旧版 PM 提示词使用了 *_task_id_placeholder。仅在恢复已有计划时接受。
        tasks_def = validate_task_plan(pm_output["tasks"], legacy=True)
        async with _db_module.async_session_factory() as db:
            await self._insert_downstream_tasks(db, pm_task_id, {**pm_output, "tasks": tasks_def})
            await db.commit()
        self._save_pm_output(pm_output)

    async def _insert_downstream_tasks(self, db: AsyncSession, pm_task_id: str, pm_output: dict) -> None:
        """在 PM 结果的同一事务中插入任务与依赖。"""
        tasks_def = pm_output.get("tasks", [])
        if not tasks_def:
            return

        role_to_task_id = {"pm": pm_task_id}
        for tdef in tasks_def:
            role = AgentRole(tdef["role"])
            if role.value in role_to_task_id:
                raise ValueError(f"duplicate task role: {role.value}")
            task_id = uuid_str()
            role_to_task_id[role.value] = task_id
            db.add(Task(
                id=task_id,
                project_id=self._project_id,
                agent_role=role,
                title=tdef.get("title", f"{role.value} task"),
                description=tdef.get("description", ""),
                status=TaskStatus.PENDING,
                input_data={
                    **tdef,
                    "project_name": pm_output.get("project_name", ""),
                    "requirement": pm_output.get("requirement", ""),
                },
                max_retries=self._settings.task_max_retries,
            ))

        await db.flush()
        for tdef in tasks_def:
            task_id = role_to_task_id[tdef["role"]]
            for dep_role in tdef["depends_on"]:
                db.add(TaskDependency(task_id=task_id, depends_on_id=role_to_task_id[dep_role]))

    def _save_pm_output(self, pm_output: dict) -> None:
        self._memory.set_project_memory(self._project_id, "pm_output", pm_output)
        self._memory.set_project_memory(self._project_id, "project_name", pm_output.get("project_name", ""))

    async def _load_tasks(self) -> list[Task]:
        async with _db_module.async_session_factory() as db:
            result = await db.execute(
                select(Task).where(Task.project_id == self._project_id)
                .options(selectinload(Task.dependencies))
            )
            return list(result.scalars())

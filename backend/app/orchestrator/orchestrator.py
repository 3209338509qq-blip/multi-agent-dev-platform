"""自研异步编排引擎。

职责：
- 从数据库构建 DAG，驱动 Scheduler 调度
- 以信号量限制并发，直接等待执行任务
- 处理任务结果：成功→检查下游就绪；失败→重试/级联 BLOCKED
- 事件广播（所有状态变更通过 EventBus 可观测）
- 项目取消（级联取消所有未终态任务）

架构：
  Orchestrator
    ├─ Scheduler     （DAG 依赖解析 + 状态追踪）
    ├─ asyncio.Task  （可取消、可观测的执行任务）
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
from app.orchestrator.attempts import finish_attempt, start_attempt
from app.orchestrator.scheduler import Scheduler
from app.orchestrator.state_machine import TaskStateMachine
from app.orchestrator.task_plan import validate_task_plan
from app.services.event_bus import EventBus, Event as BusEvent, EventCommitError
from app.services.event_types import (
    AGENT_STAGE, PROJECT_CANCELLED, PROJECT_COMPLETED, PROJECT_FAILED, PROJECT_STARTED,
    TASK_BLOCKED, TASK_CANCELLED, TASK_COMPLETED, TASK_FAILED, TASK_RETRYING,
)
from app.services.memory import MemoryService
from app.services import artifacts
from app.skills import active_skills

logger = logging.getLogger("madp.orchestrator")


class AgentRegistry:
    """按角色管理执行器，支持测试时注入脚本化实现。"""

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
        self._slots: asyncio.Semaphore
        self._pending_results: dict[str, asyncio.Task[AgentResult]] = {}
        self._debug_rounds: dict[str, int] = {}
        self._retained_roles: set[AgentRole] = set()
        self._tested_revision: str | None = None
        self._retest_reason: str | None = None
        self._debug_task: asyncio.Task[AgentResult] | None = None

    async def run(self) -> ProjectStatus:
        """运行任务图，并在写入项目终态前等待 Worker 退出。"""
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
                async with self._event_bus.transaction() as (_, events):
                    events.append(BusEvent(
                        type=PROJECT_STARTED, project_id=self._project_id,
                        payload={"task_count": len(tasks), "run_tokens": 0, "token_budget": self._budget.limit},
                    ))
                tester = self._registry.get(AgentRole.TEST)
                if tester and any(t.agent_role in (AgentRole.PM, AgentRole.TEST) and t.status == TaskStatus.PENDING
                                  for t in tasks):
                    await tester.preflight()
                self._slots = asyncio.Semaphore(self._settings.max_parallel_tasks)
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
                        if future.cancelled():
                            result = AgentResult(TaskStatus.FAILED, error="执行任务意外中断", retryable=False)
                        else:
                            result = future.result()
                        await self._process_result(task_id, result)
        except asyncio.CancelledError:
            self._cancel_event.set()
        except Exception as exc:
            logger.exception("Project %s failed", self._project_id)
            failure = str(exc)
        finally:
            cancel_waiter.cancel()
            workers = [*self._pending_results.values(), *self._retry_timers.values()]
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
        self._scheduler.mark_running(task_id)
        self._pending_results[task_id] = asyncio.create_task(self._execute_in_slot(task_id), name=f"task-{task_id}")

    async def _execute_in_slot(self, task_id: str) -> AgentResult:
        async with self._slots:
            if self._cancel_event.is_set():
                raise asyncio.CancelledError
            try:
                return await self._execute_task(task_id)
            except EventCommitError:
                # Recording failed. Do not repeat an agent which may already have run.
                raise
            except Exception as exc:
                logger.exception("Task %s crashed", task_id)
                return AgentResult(status=TaskStatus.FAILED, error=str(exc))

    async def _execute_task(self, task_id: str) -> AgentResult:
        """执行单个任务：查 DB → 构建上下文 → 调用 Agent → 记录运行。"""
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

            if role in (AgentRole.PM, AgentRole.ARCHITECT) and task.retry_count and isinstance(task.output_data, dict):
                fields = task.output_data.get("retry_fields")
                if isinstance(fields, list):
                    inherited = {**inherited, "retry_fields": fields}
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
                **self._memory.context(self._project_id, task.id, role.value),
                config=config,
                skills=skills,
                retry_count=task.retry_count,
                tested_revision=self._tested_revision if role == AgentRole.GIT else None,
            )

        return await self._execute_attempt(agent, ctx)

    async def _execute_attempt(
        self, agent: BaseAgent, ctx: AgentContext, debug_round: int | None = None,
    ) -> AgentResult:
        run_id = await start_attempt(self._event_bus, ctx, debug_round)
        if ctx.agent_role == AgentRole.BACKEND:
            task_id = ctx.task_id

            async def progress(stage: str) -> None:
                await self._event_bus.emit(BusEvent(
                    type=AGENT_STAGE, project_id=self._project_id, task_id=task_id, run_id=run_id,
                    payload={"role": AgentRole.BACKEND.value, "stage": stage},
                ))

            ctx.on_stage = progress
        t0 = time.monotonic()
        result, status = await self._invoke_agent(agent, ctx)
        result.duration_ms = int((time.monotonic() - t0) * 1000)
        await finish_attempt(self._event_bus, self._memory, self._budget, ctx, run_id, result, status, debug_round)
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
                    asyncio.create_task(self._run_checked(agent, ctx)), timeout=self._settings.agent_timeout_seconds
                )
            if result.status == TaskStatus.SUCCESS:
                if ctx.agent_role == AgentRole.PM and result.output_data and "tasks" in result.output_data:
                    result.output_data = {
                        **result.output_data,
                        "tasks": validate_task_plan(result.output_data["tasks"]),
                    }
                run_status = RunStatus.SUCCESS
        except asyncio.CancelledError:
            # A provider can cancel its own operation. Only propagate cancellation
            # requested by the parent, otherwise record an interrupted attempt.
            if asyncio.current_task().cancelling() or self._cancel_event.is_set():
                raise
            result = AgentResult(TaskStatus.FAILED, error="Agent 执行意外中断", retryable=False)
        except asyncio.TimeoutError:
            run_status = RunStatus.TIMEOUT
            result = AgentResult(status=TaskStatus.FAILED, error="agent timeout")
        except Exception as exc:
            logger.exception("Agent %s crashed on task %s", ctx.agent_role.value, ctx.task_id)
            result = AgentResult(status=TaskStatus.FAILED, error=str(exc))

        result.estimated_tokens = usage.estimated_tokens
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
        """Keep each task transition and its replay events in one transaction."""
        previous = self._scheduler.get_status(task_id)
        if result.status != TaskStatus.SUCCESS:
            TaskStateMachine.transition(previous, TaskStatus.FAILED, task_id)
            await self._handle_failure(task_id, result)
            return

        TaskStateMachine.transition(previous, TaskStatus.SUCCESS, task_id)
        async with self._event_bus.transaction() as (db, events):
            task = await db.get(Task, task_id)
            task.status = TaskStatus.SUCCESS
            task.output_data = result.output_data
            task.error = None
            task.finished_at = datetime.now(timezone.utc)
            is_pm = task.agent_role == AgentRole.PM and bool(result.output_data)
            if is_pm:
                await self._insert_downstream_tasks(db, task_id, result.output_data)
            events.append(BusEvent(
                type=TASK_COMPLETED, project_id=self._project_id, task_id=task_id,
                payload={"output_keys": list((result.output_data or {}).keys())},
            ))

        ready = self._scheduler.mark_success(task_id)
        if is_pm:
            self._save_pm_output(result.output_data)
            self._scheduler.build(await self._load_tasks())
            for pending_id in self._pending_results:
                self._scheduler.mark_running(pending_id)
            ready = self._scheduler.ready_tasks()
        if not self._cancel_event.is_set():
            for child_id in ready:
                self._enqueue_task(child_id)

    async def _fail_and_block(
        self, db: AsyncSession, events: list[BusEvent], task: Task, *, debug_round: int | None = None,
    ) -> None:
        """A failed repair and an exhausted retry have the same downstream effects."""
        now = datetime.now(timezone.utc)
        task.status = TaskStatus.FAILED
        task.finished_at = now
        blocked = self._scheduler.mark_failed(task.id)
        if blocked:
            await db.execute(update(Task).where(Task.id.in_(blocked)).values(
                status=TaskStatus.BLOCKED, finished_at=now,
            ))
            events.extend(BusEvent(
                type=TASK_BLOCKED, project_id=self._project_id, task_id=child, ts=now,
                payload={"blocked_by": task.id},
            ) for child in blocked)
        payload = {"error": task.error}
        if debug_round is not None:
            payload["debug_rounds"] = debug_round
        events.append(BusEvent(type=TASK_FAILED, project_id=self._project_id, task_id=task.id, ts=now, payload=payload))

    async def _handle_failure(self, task_id: str, result: AgentResult) -> None:
        debugger = self._registry.get(AgentRole.DEBUG)
        round_no = self._debug_rounds.get(task_id, 0) + 1
        async with self._event_bus.transaction() as (db, events):
            task = await db.get(Task, task_id)
            task.error = result.error
            task.output_data = result.output_data
            repair = (
                task.agent_role == AgentRole.TEST and result.retryable and debugger is not None
                and (result.output_data or {}).get("phase") not in {"environment", "install"}
                and round_no <= getattr(self._settings, "debug_max_rounds", 0)
                and not self._cancel_event.is_set()
            )
            # After the last repair, do not spend retries executing identical tests.
            retry = result.retryable and task_id not in self._debug_rounds and task.retry_count < task.max_retries
            if not repair and not retry:
                await self._fail_and_block(db, events, task)
                return
            TaskStateMachine.transition(TaskStatus.FAILED, TaskStatus.RETRYING, task_id)
            task.status = TaskStatus.RETRYING
            if repair:
                payload = {"debug_round": round_no}
            else:
                task.retry_count += 1
                payload = {"retry_count": task.retry_count}
            events.append(BusEvent(
                type=TASK_RETRYING, project_id=self._project_id, task_id=task_id,
                payload={**payload, "error": result.error},
            ))

        self._scheduler.mark_retrying(task_id)
        if self._cancel_event.is_set():
            return
        if not repair:
            delay = min(2 ** (task.retry_count - 1), 30)
            self._retry_timers[task_id] = asyncio.create_task(asyncio.sleep(delay))
            return

        self._debug_rounds[task_id] = round_no
        self._debug_task = asyncio.create_task(self._run_debug_round(task_id, debugger, result, round_no))
        try:
            outcome = await self._debug_task
        finally:
            self._debug_task = None
        if self._cancel_event.is_set():
            return
        if outcome.status == TaskStatus.SUCCESS:
            self._enqueue_task(task_id)
            return
        TaskStateMachine.transition(TaskStatus.RETRYING, TaskStatus.FAILED, task_id)
        async with self._event_bus.transaction() as (db, events):
            task = await db.get(Task, task_id)
            if (outcome.output_data or {}).get("repair_blocked") == "test_conflict":
                task.output_data = {**(task.output_data or {}), "repair_blocked": "test_conflict"}
            task.error = f"{result.error or '测试未通过'}。自动修复失败：{outcome.error or '未生成可用补丁'}"
            await self._fail_and_block(db, events, task, debug_round=round_no)

    async def _run_debug_round(
        self, task_id: str, debug_agent: BaseAgent, failed_result: AgentResult, debug_round: int,
    ) -> AgentResult:
        """在 TestAgent 失败后运行一轮 DebugAgent 自动修复并记录运行与事件。"""
        async with _db_module.async_session_factory() as db:
            project = await db.get(Project, self._project_id)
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
            **self._memory.context(self._project_id, task_id, AgentRole.DEBUG.value),
            config=(project.config or {}) if project else {},
        )

        return await self._execute_attempt(debug_agent, debug_ctx, debug_round)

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
        self._memory.update_project_memory(self._project_id, {
            "pm_output": pm_output, "project_name": pm_output.get("project_name", ""),
        })

    async def _load_tasks(self) -> list[Task]:
        async with _db_module.async_session_factory() as db:
            result = await db.execute(
                select(Task).where(Task.project_id == self._project_id)
                .options(selectinload(Task.dependencies))
            )
            return list(result.scalars())

"""Project run admission, cancellation and interrupted-run recovery."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from sqlalchemy import select, update

from app import database
from app.agents.registry import ModelConfigurationError, get_registry
from app.api.project_access import check_project_version, exclusive_workspace, require_project, workspace_lock
from app.config import get_settings
from app.models import (
    ACTIVE_PROJECT_STATUSES, AgentRole, AgentRun, Project, ProjectStatus, RunStatus, Task, TaskStatus,
)
from app.orchestrator import Orchestrator
from app.schemas import ProjectIterateRequest
from app.services.event_bus import Event as BusEvent, EventCommitError, event_bus
from app.services.event_types import PROJECT_CANCELLED, PROJECT_FAILED, TASK_CANCELLED
from app.services.memory import MemoryService
from app.services.preview_runner import preview_runner

logger = logging.getLogger("madp.api.project_runs")
router = APIRouter()

_RETRY_FROM = {ProjectStatus.PLANNING, ProjectStatus.FAILED, ProjectStatus.CANCELLED}
_ITERATE_FROM = {ProjectStatus.COMPLETED, ProjectStatus.FAILED, ProjectStatus.CANCELLED}
_ITERATION_ROLES = {
    AgentRole.BACKEND, AgentRole.FRONTEND, AgentRole.TEST, AgentRole.REVIEW, AgentRole.DEBUG, AgentRole.GIT,
}


@router.post("/{project_id}/run", dependencies=[Depends(exclusive_workspace)])
async def run_project(project_id: str, request: Request, expected_updated_at: datetime | None = None):
    """原子领取运行资格，再启动后台任务。"""
    return await _start(project_id, request.app.state.project_runs, expected_updated_at)


@router.post("/{project_id}/iterate", dependencies=[Depends(exclusive_workspace)])
async def iterate_project(project_id: str, body: ProjectIterateRequest, request: Request,
                          expected_updated_at: datetime | None = None):
    """在已有项目上追加增量迭代需求，保留 PM/架构产物并重跑编码、测试、审查与交付。"""
    feedback = body.feedback.strip()
    if not feedback:
        raise HTTPException(422, "迭代需求不能为空")
    return await _start(project_id, request.app.state.project_runs, expected_updated_at, feedback)


async def _start(project_id: str, runs: dict, expected: datetime | None, feedback: str | None = None):
    """Validate before stopping a preview. Open the write transaction only after it has stopped."""
    if project_id in runs:
        raise HTTPException(409, "Project already has an active run")
    async with database.async_session_factory() as db:
        project = await require_project(db, project_id)
        check_project_version(project, expected)
        if project.status not in (_ITERATE_FROM if feedback else _RETRY_FROM):
            action = "iterate" if feedback else "run"
            raise HTTPException(409, f"Project status is {project.status.value}, cannot {action}")

    try:
        registry = get_registry()
    except ModelConfigurationError as exc:
        raise HTTPException(503, str(exc)) from exc
    await preview_runner.stop(project_id)
    settings = get_settings()
    orch = Orchestrator(project_id, registry, event_bus, MemoryService(settings.workspace_root), settings)
    now = datetime.now(timezone.utc)
    response = {"status": "started", "project_id": project_id}
    values = {"updated_at": now, "status": ProjectStatus.ARCHITECTING}
    if feedback:
        config = dict(project.config or {})
        iterations = list(config.get("iterations") or [])
        number = len(iterations) + 1
        iterations.append({"round": number, "feedback": feedback, "ts": now.isoformat()})
        values.update(
            config={**config, "iterations": iterations},
            requirement=f"{project.requirement}\n\n[迭代需求 #{number}]\n{feedback}",
            status=ProjectStatus.CODING,
        )
        response["iteration"] = number

    async with database.async_session_factory() as db:
        # Both entry points compare the preflight snapshot, even for older clients.
        claimed = await db.scalar(update(Project).where(
            Project.id == project_id, Project.status == project.status, Project.updated_at == project.updated_at,
        ).values(**values).returning(Project.id))
        if not claimed:
            raise HTTPException(409, "项目信息已变化，本次操作未执行。请核对最新信息后重试。")

        reset = Task.status != TaskStatus.SUCCESS
        if feedback:
            downstream = await db.scalar(select(Task.id).where(
                Task.project_id == project_id, Task.agent_role != AgentRole.PM,
            ).limit(1))
            reset = reset | Task.agent_role.in_(_ITERATION_ROLES if downstream else {AgentRole.PM})
        await db.execute(update(Task).where(Task.project_id == project_id, reset).values(
            status=TaskStatus.PENDING, retry_count=0, started_at=None, finished_at=None, output_data=None, error=None,
        ))
        await db.execute(update(AgentRun).where(
            AgentRun.project_id == project_id, AgentRun.status == RunStatus.RUNNING,
        ).values(status=RunStatus.FAILED, finished_at=now, error="previous run interrupted"))
        await db.commit()
        # No suspension between a successful commit and registering the background task.
        task = asyncio.create_task(_run_orchestrator(orch, project_id, runs))
        runs[project_id] = (orch, task)
    return response


@router.post("/{project_id}/cancel")
async def cancel_project(project_id: str, request: Request, expected_updated_at: datetime | None = None):
    async with workspace_lock(project_id):
        if expected_updated_at is not None:
            async with database.async_session_factory() as db:
                project = await require_project(db, project_id)
                if project.status == ProjectStatus.CANCELLED:
                    return {"status": "cancelled", "project_id": project_id}
                check_project_version(project, expected_updated_at)
        running = request.app.state.project_runs.get(project_id)
        if running:
            orch, task = running
            await orch.cancel()
        else:
            try:
                await _cancel_inactive_project(project_id)
            except EventCommitError as exc:
                logger.exception("Could not commit cancellation for %s", project_id)
                raise HTTPException(503, "Cancellation could not be saved; retry") from exc

    if running:
        status = await asyncio.shield(task)
        if status is None:
            raise HTTPException(503, "Cancellation could not be saved; retry")
        if status != ProjectStatus.CANCELLED:
            raise HTTPException(409, "Project run has already finished")
    return {"status": "cancelled", "project_id": project_id}


async def _cancel_inactive_project(project_id: str) -> None:
    # 运行锁下没有 Worker。允许重试上次 Worker 已退出但未提交的取消。
    async with event_bus.transaction() as (db, events):
        now = datetime.now(timezone.utc)
        result = await db.execute(
            update(Project).where(
                Project.id == project_id,
                Project.status.in_((ProjectStatus.PLANNING, *ACTIVE_PROJECT_STATUSES)),
            ).values(status=ProjectStatus.CANCELLED, updated_at=now).returning(Project.id)
        )
        if result.scalar_one_or_none() is None:
            project = await db.get(Project, project_id)
            if not project:
                raise HTTPException(404, "Project not found")
            if project.status == ProjectStatus.CANCELLED:
                return
            raise HTTPException(409, f"Project status is {project.status.value}, cannot cancel")

        result = await db.execute(
            update(Task).where(
                Task.project_id == project_id,
                Task.status.in_([TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.RETRYING]),
            ).values(status=TaskStatus.CANCELLED, finished_at=now).returning(Task.id)
        )
        events.extend(BusEvent(type=TASK_CANCELLED, project_id=project_id, task_id=task_id, ts=now)
                      for task_id in result.scalars())
        await db.execute(
            update(AgentRun).where(AgentRun.project_id == project_id, AgentRun.status == RunStatus.RUNNING)
            .values(status=RunStatus.CANCELLED, finished_at=now)
        )
        events.append(BusEvent(
            type=PROJECT_CANCELLED, project_id=project_id, ts=now,
            payload={"final_status": ProjectStatus.CANCELLED.value},
        ))


async def recover_interrupted_project_runs() -> None:
    """单后端进程启动时，将上次中断的运行标为可重跑。"""
    now = datetime.now(timezone.utc)
    reason = "previous run interrupted by backend restart"
    async with event_bus.transaction() as (db, events):
        result = await db.scalars(
            update(Project).where(Project.status.in_(ACTIVE_PROJECT_STATUSES))
            .values(status=ProjectStatus.FAILED, updated_at=now).returning(Project.id)
        )
        project_ids = list(result)
        if not project_ids:
            return

        await db.execute(
            update(Task).where(
                Task.project_id.in_(project_ids),
                Task.status.in_([TaskStatus.RUNNING, TaskStatus.RETRYING]),
            ).values(status=TaskStatus.FAILED, error=reason, finished_at=now)
        )
        await db.execute(
            update(Task).where(Task.project_id.in_(project_ids), Task.status == TaskStatus.PENDING)
            .values(status=TaskStatus.BLOCKED, error=reason, finished_at=now)
        )
        await db.execute(
            update(AgentRun).where(AgentRun.project_id.in_(project_ids), AgentRun.status == RunStatus.RUNNING)
            .values(status=RunStatus.FAILED, error=reason, finished_at=now)
        )
        # 与状态变更同一次提交，重启后 REST 和 WebSocket 可以回放。
        events.extend(BusEvent(
            type=PROJECT_FAILED, project_id=project_id, ts=now,
            payload={"final_status": ProjectStatus.FAILED.value, "reason": reason},
        ) for project_id in project_ids)
    logger.warning("Recovered %d interrupted project runs", len(project_ids))


async def shutdown_project_runs(app: FastAPI) -> None:
    runs = list(app.state.project_runs.values())
    for orch, _ in runs:
        await orch.cancel()
    await asyncio.gather(*(task for _, task in runs), return_exceptions=True)


async def _run_orchestrator(orch: Orchestrator, project_id: str, runs: dict) -> ProjectStatus | None:
    try:
        result = await orch.run()
        logger.info("Project %s finished: %s", project_id, result.value)
        return result
    except Exception:
        logger.exception("Orchestrator failed for project %s", project_id)
        return None
    finally:
        runs.pop(project_id, None)

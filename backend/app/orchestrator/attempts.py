"""Write each agent attempt and its replay events together, including automatic repairs."""
from datetime import datetime, timezone
import logging

from sqlalchemy import update

from app.agents import AgentContext, AgentResult
from app.llm.usage import RunBudget
from app.models import (
    ACTIVE_PROJECT_STATUSES, AgentRole, AgentRun, Project, ProjectStatus, RunStatus, Task, TaskStatus, uuid_str,
)
from app.services.event_bus import Event, EventBus
from app.services.event_types import AGENT_COMPLETED, AGENT_FAILED, AGENT_STARTED, TASK_STARTED
from app.services.memory import MemoryService

logger = logging.getLogger("madp.attempts")

_STAGES = {
    AgentRole.BACKEND: ProjectStatus.CODING,
    AgentRole.FRONTEND: ProjectStatus.CODING,
    AgentRole.TEST: ProjectStatus.TESTING,
    AgentRole.REVIEW: ProjectStatus.REVIEWING,
    AgentRole.GIT: ProjectStatus.REVIEWING,
}


async def start_attempt(bus: EventBus, ctx: AgentContext, debug_round: int | None) -> str:
    now = datetime.now(timezone.utc)
    role = ctx.agent_role
    run_id = uuid_str()
    payload = {"role": role.value}
    async with bus.transaction() as (db, events):
        if debug_round is None:
            # A repair runs under the retrying test task and must not restart its clock.
            stage = _STAGES.get(role, ProjectStatus.ARCHITECTING)
            await db.execute(update(Project).where(
                Project.id == ctx.project_id, Project.status.in_(ACTIVE_PROJECT_STATUSES),
                Project.status != stage,
            ).values(status=stage))
            await db.execute(update(Task).where(Task.id == ctx.task_id).values(
                status=TaskStatus.RUNNING, started_at=now, finished_at=None,
            ))
            events.append(Event(type=TASK_STARTED, project_id=ctx.project_id, task_id=ctx.task_id, ts=now))
            payload["skill_ids"] = [skill.name for skill in ctx.skills]
        else:
            payload["debug_round"] = debug_round
        db.add(AgentRun(
            id=run_id, task_id=ctx.task_id, agent_role=role, project_id=ctx.project_id,
            status=RunStatus.RUNNING, started_at=now,
        ))
        events.append(Event(
            type=AGENT_STARTED, project_id=ctx.project_id, task_id=ctx.task_id,
            run_id=run_id, payload=payload, ts=now,
        ))
    return run_id


async def finish_attempt(
    bus: EventBus, memory: MemoryService, budget: RunBudget, ctx: AgentContext,
    run_id: str, result: AgentResult, status: RunStatus, debug_round: int | None,
) -> None:
    now = datetime.now(timezone.utc)
    details = {"status": result.status.value, "duration_ms": result.duration_ms}
    if debug_round is not None:
        details["debug_round"] = debug_round
    payload = {
        **details, "role": ctx.agent_role.value, "total_tokens": result.total_tokens,
        "prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
        "attempt_estimated_tokens": result.estimated_tokens,
        "run_tokens": budget.used, "estimated_tokens": budget.estimated, "token_budget": budget.limit,
    }
    if debug_round is not None:
        payload.update(error=result.error, fixes_applied=(result.output_data or {}).get("fixes_applied", []))

    async with bus.transaction() as (db, events):
        await db.execute(update(AgentRun).where(AgentRun.id == run_id).values(
            status=status, prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
            duration_ms=result.duration_ms, model=result.model, error=result.error, finished_at=now,
        ))
        events.append(Event(
            type=AGENT_COMPLETED if status == RunStatus.SUCCESS else AGENT_FAILED,
            project_id=ctx.project_id, task_id=ctx.task_id, run_id=run_id, payload=payload, ts=now,
        ))

    # A failed cache write must not cause a second billable call or repeat a Git commit.
    try:
        memory.append_agent_memory(ctx.project_id, ctx.agent_role.value, {
            **details, "task_id": ctx.task_id, "error": result.error, "ts": now.isoformat(),
        })
    except OSError:
        logger.exception("Could not update memory for attempt %s", run_id)

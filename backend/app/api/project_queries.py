"""Project details, task graphs, paginated activity and delivery reports."""
from collections import defaultdict
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import and_, case, func, null, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, with_expression

from app.api.project_access import require_project
from app.database import get_db
from app.models import ACTIVE_PROJECT_STATUSES, AgentRun, Event, Project, ProjectStatus, RunStatus, Task, TaskStatus
from app.schemas import (
    AgentRunOut, AgentRunPage, EventOut, ProjectDetailOut, ProjectMetricsOut, ProjectOut,
    ProjectPage, ProjectSearch, TaskOut,
)
from app.services.event_bus import MAX_EVENT_CURSOR, read_project_events
from app.services.event_types import (
    AGENT_COMPLETED, AGENT_FAILED, AGENT_STARTED, PROJECT_CANCELLED, PROJECT_COMPLETED, PROJECT_FAILED, PROJECT_STARTED,
)
from app.services.report import build_project_report

router = APIRouter()
LIVE_TASKS = (TaskStatus.RUNNING, TaskStatus.RETRYING)


@router.get("", response_model=list[ProjectOut])
async def list_projects(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Project).order_by(Project.created_at.desc()))
    return list(result.scalars().all())


SUMMARY_LENGTH = 160


def _match_excerpt(db: AsyncSession, body: ProjectSearch):
    """Select just the matched text and nearby context, never an unbounded requirement."""
    if not (body.include_match and body.query and body.scope == "all"):
        return ()
    locate = func.strpos if db.get_bind().dialect.name == "postgresql" else func.instr
    pos = locate(func.lower(Project.requirement), func.lower(body.query))
    start = case((pos <= 24, 1), else_=pos - 24)
    # Both databases count Unicode characters and return a one-based position.
    late = (pos > 0) & (pos + len(body.query) - 1 > SUMMARY_LENGTH)
    return (case((late & ~Project.name.icontains(body.query, autoescape=True),
                  func.substr(Project.requirement, start, len(body.query) + 72))).label("match_excerpt"),)


@router.post("/search", response_model=ProjectPage, response_model_exclude_none=True)
async def search_projects(body: ProjectSearch, db: AsyncSession = Depends(get_db)):
    """The search text may include requirements. Keep it out of access log URLs."""
    active = Project.status.in_(ACTIVE_PROJECT_STATUSES)
    matches = []
    if body.category == "active":
        matches.append(active)
    elif body.category != "all":
        matches.append(Project.status == ProjectStatus(body.category))
    if body.stage:
        statuses = LIVE_TASKS if body.category == "active" else (TaskStatus.FAILED,)
        matches.append(select(Task.id).where(
            Task.project_id == Project.id, Task.agent_role == body.stage, Task.status.in_(statuses),
        ).exists())
    if body.query:
        text = Project.name.icontains(body.query, autoescape=True)
        if body.scope == "all":
            text |= Project.requirement.icontains(body.query, autoescape=True)
        matches.append(text)
    predicate = and_(true(), *matches)
    # The counters describe the whole workspace, including when the page is empty.
    counts = (await db.execute(select(
        func.count(Project.id).label("total"),
        func.count().filter(active).label("active"),
        func.count().filter(Project.status == ProjectStatus.COMPLETED).label("completed"),
        func.count().filter(Project.status == ProjectStatus.FAILED).label("failed"),
        func.count().filter(predicate).label("matched"),
    ))).mappings().one()
    page = min(body.page, max(1, (counts["matched"] + body.limit - 1) // body.limit))
    items = []
    if counts["matched"]:
        order = {"updated": Project.updated_at.desc(), "created": Project.created_at.desc(),
                 "name": func.lower(Project.name)}[body.sort]
        # Only aggregate task rows for visible projects. No configs, paths or task payloads.
        rows = (await db.execute(select(
            Project.id, Project.name, Project.status, Project.created_at, Project.updated_at,
            func.substr(Project.requirement, 1, SUMMARY_LENGTH).label("requirement"),
            *_match_excerpt(db, body),
        ).where(predicate).order_by(order, Project.id)
            .offset((page - 1) * body.limit).limit(body.limit))).mappings().all()
        # A bounded number of enum groups per visible project, even for long histories.
        grouped = (Task.project_id, Task.status, Task.agent_role)
        tasks = await db.execute(select(*grouped, func.count()).where(
            Task.project_id.in_([row["id"] for row in rows])
        ).group_by(*grouped).order_by(*grouped))
        progress = defaultdict(list)
        for key, status, role, count in tasks:
            progress[key].append((status, role, count))
        for row in rows:
            groups = progress[row["id"]]
            stages = [
                {"role": role, "status": status.value, "count": n}
                for status, role, n in groups
                if (row["status"] in ACTIVE_PROJECT_STATUSES and status in LIVE_TASKS)
                or (row["status"] == ProjectStatus.FAILED and status == TaskStatus.FAILED)
            ]
            items.append(dict(row, task_count=sum(n for _, _, n in groups), stages=stages,
                              completed_tasks=sum(n for s, _, n in groups if s == TaskStatus.SUCCESS),
                              blocked_tasks=sum(n for s, _, n in groups if s == TaskStatus.BLOCKED)))
    return dict(counts, page=page, items=items)


async def _tasks(db: AsyncSession, project_id: str, *, include_inputs: bool = True) -> list[TaskOut]:
    query = select(Task).where(Task.project_id == project_id).order_by(Task.created_at, Task.id)
    if not include_inputs:
        # Every agent may carry the whole brief. Keep the public schema while
        # skipping the repeated JSON at the DB boundary on workbench refreshes.
        query = query.options(with_expression(Task.input_data, null()))
    tasks = await db.scalars(query.options(selectinload(Task.dependencies)))
    result = []
    for task in tasks:
        item = TaskOut.model_validate(task)
        item.dependency_ids = [d.depends_on_id for d in task.dependencies]
        result.append(item)
    return result


@router.get("/{project_id}", response_model=ProjectDetailOut)
async def get_project(project_id: str, db: AsyncSession = Depends(get_db), include_inputs: bool = True):
    project = await require_project(db, project_id)
    # Validate the scalar fields separately to avoid lazy loading Project.tasks.
    return ProjectDetailOut(**ProjectOut.model_validate(project).model_dump(),
                            tasks=await _tasks(db, project_id, include_inputs=include_inputs))


@router.get("/{project_id}/tasks", response_model=list[TaskOut])
async def list_tasks(project_id: str, db: AsyncSession = Depends(get_db)):
    await require_project(db, project_id)
    return await _tasks(db, project_id)


def _token_count(payload: object, key: str) -> int:
    # Read the JSON object intact. SQLite extracts booleans as integers and
    # PostgreSQL's .as_integer() rejects malformed or >32-bit historical totals.
    value = payload.get(key) if isinstance(payload, dict) else None
    return value if type(value) is int and value > 0 else 0


def _terminal_history(project_id: str):
    # Estimates are cumulative within a run. Summing intermediate agent
    # snapshots would count earlier calls multiple times.
    return select(Event.id, Event.type, Event.ts, Event.payload).where(
        Event.project_id == project_id, Event.type.in_((PROJECT_COMPLETED, PROJECT_FAILED, PROJECT_CANCELLED)),
    )


def _estimated_tokens(history) -> int:
    return sum(_token_count(row.payload, "estimated_tokens") for row in history)


async def _with_usage(db: AsyncSession, project_id: str, runs, *, page=False) -> list[AgentRunOut]:
    """Use the provider's billed total, even when input/output were not broken down."""
    if not runs:
        return []
    query = select(Event.run_id, Event.payload).where(
        Event.project_id == project_id, Event.type.in_((AGENT_COMPLETED, AGENT_FAILED)),
    )
    if page:
        query = query.where(Event.run_id.in_([run.id for run in runs]))
    totals = {}
    for run_id, payload in await db.execute(query):
        # Older rows only carry the whole run's cumulative estimate. Never
        # treat it as the usage of the attempt that emitted the event.
        estimate = payload.get("attempt_estimated_tokens") if isinstance(payload, dict) else None
        totals[run_id] = (_token_count(payload, "total_tokens"),
                          estimate if type(estimate) is int and estimate >= 0 else None)
    result = []
    for run in runs:
        item = AgentRunOut.model_validate(run)
        reported, item.estimated_tokens = totals.get(run.id, (0, None))
        item.total_tokens = max(item.prompt_tokens + item.completion_tokens, reported)
        result.append(item)
    return result


async def _attempt_ids(db: AsyncSession, project_id: str, start_seq: int):
    # Replay exposes the persisted event ID as seq, including for legacy rows.
    # Attempts and agent_started events are committed together. A task or a
    # timestamp alone cannot distinguish retries from subsequent project runs.
    belongs = Event.project_id == project_id
    if not await db.scalar(select(Event.id).where(
        belongs, Event.id == start_seq, Event.type == PROJECT_STARTED,
    )):
        raise HTTPException(404, "找不到这次项目运行，请检查链接或选择全部运行")
    boundary = select(func.min(Event.id)).where(
        belongs, Event.id > start_seq,
        Event.type.in_((PROJECT_STARTED, PROJECT_COMPLETED, PROJECT_FAILED, PROJECT_CANCELLED)),
    ).correlate(None).scalar_subquery()
    return select(Event.run_id).where(
        belongs, Event.type == AGENT_STARTED, Event.id > start_seq,
        func.coalesce(Event.id < boundary, true()),
    )


@router.get("/{project_id}/runs", response_model=AgentRunPage)
async def list_runs(
    project_id: str,
    task_id: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    status: RunStatus | None = None,
    start_seq: int | None = Query(None, ge=1, le=2147483647),
    sort: Literal["latest", "duration"] = "latest",
):
    await require_project(db, project_id)

    filters = [AgentRun.project_id == project_id]
    if task_id is not None:
        filters.append(AgentRun.task_id == task_id)
    if status is not None:
        filters.append(AgentRun.status == status)
    if start_seq is not None:
        filters.append(AgentRun.id.in_(await _attempt_ids(db, project_id, start_seq)))
    total = await db.scalar(select(func.count()).select_from(AgentRun).where(*filters))
    order = [AgentRun.started_at.desc(), AgentRun.id.desc()]
    if sort == "duration":
        # Running attempts have no completed duration. A measured zero still
        # ranks ahead of them. Keep time and ID as stable pagination tie-breakers.
        measured = and_(AgentRun.status != RunStatus.RUNNING, AgentRun.duration_ms >= 0)
        order.insert(0, case((measured, AgentRun.duration_ms), else_=-1).desc())
    items = await db.scalars(
        select(AgentRun).where(*filters)
        .order_by(*order)
        .offset(offset).limit(limit)
    )
    return {"total": total, "items": await _with_usage(db, project_id, items.all(), page=True)}


@router.get("/{project_id}/events", response_model=list[EventOut])
async def list_events(
    project_id: str, after_seq: int = Query(0, ge=0, le=MAX_EVENT_CURSOR), db: AsyncSession = Depends(get_db),
):
    await require_project(db, project_id)
    events = await read_project_events(db, project_id, after_seq)
    return [event.to_dict() for event in events]


@router.get("/{project_id}/report")
async def export_project_report(project_id: str, format: str = "markdown", db: AsyncSession = Depends(get_db)):
    if format != "markdown":
        raise HTTPException(422, "目前仅支持 format=markdown")
    project = await require_project(db, project_id)
    tasks = list(await db.scalars(select(Task).where(Task.project_id == project_id).order_by(Task.created_at)))
    runs = list(await db.scalars(select(AgentRun).where(AgentRun.project_id == project_id).order_by(AgentRun.started_at)))
    history = (await db.execute(_terminal_history(project_id).order_by(Event.id))).all()
    # Agent attempts include retries and parallel tasks. Count project starts independently.
    starts, latest = (await db.execute(select(func.count(), func.max(Event.id)).where(
        Event.project_id == project_id, Event.type == PROJECT_STARTED,
    ))).one()
    loaded_skills: set[str] | None = None
    if latest is not None:
        selections = await db.scalars(select(Event.payload["skill_ids"]).where(
            Event.project_id == project_id, Event.id > latest, Event.type == AGENT_STARTED,
        ))
        for ids in selections:
            if isinstance(ids, list):
                if loaded_skills is None:
                    loaded_skills = set()
                loaded_skills.update(name for name in ids if isinstance(name, str))
    content = build_project_report(
        project, tasks, await _with_usage(db, project_id, runs), estimated=_estimated_tokens(history),
        starts=starts, loaded_skills=loaded_skills, history=history,
    )
    return Response(
        content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="report-{project_id[:8]}.md"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/{project_id}/metrics", response_model=ProjectMetricsOut)
async def get_project_metrics(project_id: str, db: AsyncSession = Depends(get_db)):
    await require_project(db, project_id)
    result = await db.execute(
        select(AgentRun).where(AgentRun.project_id == project_id).order_by(AgentRun.started_at)
    )
    runs = await _with_usage(db, project_id, result.scalars().all())
    prompt_tokens = sum(r.prompt_tokens or 0 for r in runs)
    completion_tokens = sum(r.completion_tokens or 0 for r in runs)
    duration_ms = sum(r.duration_ms or 0 for r in runs)
    return ProjectMetricsOut(
        project_id=project_id,
        total_runs=len(runs),
        total_prompt_tokens=prompt_tokens,
        total_completion_tokens=completion_tokens,
        total_tokens=sum(run.total_tokens for run in runs),
        estimated_tokens=_estimated_tokens(await db.execute(_terminal_history(project_id))),
        total_duration_ms=duration_ms,
        runs=runs,
    )

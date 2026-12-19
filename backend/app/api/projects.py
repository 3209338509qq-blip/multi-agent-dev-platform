"""项目 API：CRUD + 运行/取消/任务列表/事件流。

Phase 2 提供核心路由；Phase 10 扩展 metrics/git/artifacts。
"""
from __future__ import annotations
import asyncio
from hashlib import sha256
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.concurrency import run_in_threadpool

from app import database
from app.database import get_db
from app.models import (
    ACTIVE_PROJECT_STATUSES, AgentRole, AgentRun, Project, ProjectStatus, RunStatus, Task, TaskStatus,
)
from app.schemas import (
    AgentRunOut, AgentRunPage, ArtifactUpdateRequest, EventOut, GitHubPublishRequest, ProjectCreate,
    ProjectDetailOut, ProjectFork, ProjectIterateRequest, ProjectMetricsOut, ProjectOut, ProjectUpdate,
    RestoreFileRequest, TaskOut,
)
from app.services.event_bus import EventBus, Event as BusEvent, EventCommitError, read_project_events
from app.services.event_types import PROJECT_CANCELLED, PROJECT_CREATED, PROJECT_FAILED, TASK_CANCELLED
from app.services.memory import MemoryService
from app.services import artifacts, deliveries, workspace_files
from app.orchestrator import Orchestrator
from app.skills import validate_skill_ids

logger = logging.getLogger("madp.api.projects")

router = APIRouter(prefix="/api/projects", tags=["projects"])


# 单进程工作台。长时间的试跑安装或推送只占用当前项目，不占用全局运行锁。
_workspace_operations: set[str] = set()


async def _exclusive_workspace(project_id: str):
    if project_id in _workspace_operations:
        raise HTTPException(409, "当前项目正在处理另一项操作，请稍后重试")
    _workspace_operations.add(project_id)
    try:
        yield
    finally:
        _workspace_operations.discard(project_id)


# ---------- 依赖注入 ----------

def _get_event_bus() -> EventBus:
    from app.services.event_bus import event_bus
    return event_bus

def _get_memory() -> MemoryService:
    from app.config import get_settings
    return MemoryService(get_settings().workspace_root)


# ---------- 创建项目（PM 任务自动生成）----------

@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectCreate, db: AsyncSession = Depends(get_db)):
    if {"iterations", "github_url", "forked_from"}.intersection(body.config):
        raise HTTPException(422, "迭代历史、交付来源与 GitHub 链接由平台维护")
    if "skill_ids" in body.config:
        try:
            validate_skill_ids(body.config["skill_ids"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    return await _create_workspace_project(body, db)


def _seed_workspace(root: Path, files: dict[str, bytes]):
    from app.services.workspace_files import create_binary

    (root / ".agent").mkdir()
    for name, data in files.items():
        create_binary(root, Path(name), data)


async def _create_workspace_project(body: ProjectCreate, db: AsyncSession, files: dict[str, bytes] | None = None):
    settings = _get_settings()
    project_id = _generate_id()
    workspace_path = Path(settings.workspace_root) / "projects" / project_id
    if workspace_path.parent.is_symlink():
        raise HTTPException(409, "项目目录不能是符号链接")
    try:
        workspace_path.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise HTTPException(409, "无法创建项目目录，请检查工作区及写入权限") from exc
    committed = False
    try:
        try:
            await run_in_threadpool(_seed_workspace, workspace_path, files or {})
        except OSError as exc:
            raise HTTPException(409, "无法创建项目文件，请检查磁盘空间、权限及文件名冲突") from exc
        project = await _insert_project(body, db, project_id, workspace_path, settings.task_max_retries)
        await db.commit()
        committed = True
    finally:
        if not committed:
            await db.rollback()
            await run_in_threadpool(shutil.rmtree, workspace_path, ignore_errors=True)

    await db.refresh(project)
    await _get_event_bus().emit(BusEvent(
        type=PROJECT_CREATED, project_id=project_id,
        payload={"name": body.name, "task_count": 1},
    ))
    return project


async def _insert_project(body: ProjectCreate, db: AsyncSession, project_id: str, workspace_path: Path, retries: int):

    project = Project(
        id=project_id,
        name=body.name,
        description=body.description,
        status=ProjectStatus.PLANNING,
        workspace_path=str(workspace_path),
        config=body.config,
        requirement=body.requirement,
    )
    db.add(project)
    await db.flush()

    # 自动生成 PM 任务（根任务，无依赖）
    pm_task = Task(
        project_id=project_id,
        agent_role=AgentRole.PM,
        title="需求分析与任务拆解",
        description=f"分析需求：{body.requirement[:200]}",
        status=TaskStatus.PENDING,
        input_data={"requirement": body.requirement, "project_name": body.name},
        max_retries=retries,
    )
    db.add(pm_task)
    return project


# ---------- 查询 ----------

@router.get("", response_model=list[ProjectOut])
async def list_projects(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Project).order_by(Project.created_at.desc()))
    return list(result.scalars().all())


@router.get("/{project_id}", response_model=ProjectDetailOut)
async def get_project(project_id: str, db: AsyncSession = Depends(get_db)):
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")

    result = await db.execute(
        select(Task).where(Task.project_id == project_id).order_by(Task.created_at)
        .options(selectinload(Task.dependencies))
    )
    tasks = list(result.scalars().all())

    task_outs = []
    for t in tasks:
        dep_ids = [d.depends_on_id for d in t.dependencies]
        out = TaskOut.model_validate(t)
        out.dependency_ids = dep_ids
        task_outs.append(out)

    # 手动构建 ProjectDetailOut，避免 Pydantic 触发 ORM 懒加载
    detail = ProjectDetailOut(
        id=project.id,
        name=project.name,
        description=project.description,
        status=project.status,
        requirement=project.requirement,
        workspace_path=project.workspace_path,
        config=project.config or {},
        created_at=project.created_at,
        updated_at=project.updated_at,
        tasks=task_outs,
    )
    return detail


@router.get("/{project_id}/tasks", response_model=list[TaskOut])
async def list_tasks(project_id: str, db: AsyncSession = Depends(get_db)):
    if not await db.get(Project, project_id):
        raise HTTPException(404, "Project not found")
    result = await db.execute(
        select(Task).where(Task.project_id == project_id).order_by(Task.created_at)
        .options(selectinload(Task.dependencies))
    )
    tasks = list(result.scalars().all())
    out = []
    for t in tasks:
        o = TaskOut.model_validate(t)
        o.dependency_ids = [d.depends_on_id for d in t.dependencies]
        out.append(o)
    return out


async def _with_usage(db: AsyncSession, project_id: str, runs, *, page=False) -> list[AgentRunOut]:
    """Use the provider's billed total, even when input/output were not broken down."""
    from app.models import Event
    from app.services.event_types import AGENT_COMPLETED, AGENT_FAILED

    if not runs:
        return []
    query = select(Event.run_id, Event.payload["total_tokens"].as_integer()).where(
        Event.project_id == project_id, Event.type.in_((AGENT_COMPLETED, AGENT_FAILED)),
    )
    if page:
        query = query.where(Event.run_id.in_([run.id for run in runs]))
    totals = dict((await db.execute(query)).all())
    result = []
    for run in runs:
        item = AgentRunOut.model_validate(run)
        total = totals.get(run.id)
        item.total_tokens = max(item.prompt_tokens + item.completion_tokens, total if isinstance(total, int) else 0)
        result.append(item)
    return result


@router.get("/{project_id}/runs", response_model=AgentRunPage)
async def list_runs(
    project_id: str,
    task_id: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    if not await db.get(Project, project_id):
        raise HTTPException(404, "Project not found")

    filters = [AgentRun.project_id == project_id]
    if task_id is not None:
        filters.append(AgentRun.task_id == task_id)
    total = await db.scalar(select(func.count()).select_from(AgentRun).where(*filters))
    items = await db.scalars(
        select(AgentRun).where(*filters)
        .order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
        .offset(offset).limit(limit)
    )
    return {"total": total, "items": await _with_usage(db, project_id, items.all(), page=True)}


@router.get("/{project_id}/events", response_model=list[EventOut])
async def list_events(project_id: str, after_seq: int = 0, db: AsyncSession = Depends(get_db)):
    if not await db.get(Project, project_id):
        raise HTTPException(404, "Project not found")
    events = await read_project_events(db, project_id, after_seq)
    return [event.to_dict() for event in events]


@router.get("/{project_id}/report")
async def export_project_report(project_id: str, format: str = "markdown", db: AsyncSession = Depends(get_db)):
    from fastapi.responses import Response
    from app.services.report import build_project_report
    from app.models import Event
    from app.services.event_types import AGENT_STARTED, PROJECT_COMPLETED, PROJECT_STARTED

    if format != "markdown":
        raise HTTPException(422, "目前仅支持 format=markdown")
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    tasks = list(await db.scalars(select(Task).where(Task.project_id == project_id).order_by(Task.created_at)))
    runs = list(await db.scalars(select(AgentRun).where(AgentRun.project_id == project_id).order_by(AgentRun.started_at)))
    # Estimates are cumulative per project run. Count only terminal snapshots.
    history = (await db.execute(select(
        Event.id, Event.type, Event.ts, Event.payload["estimated_tokens"].as_integer().label("estimate"),
        Event.payload["delivery"].label("delivery"),
    ).where(
        Event.project_id == project_id, Event.type.in_((PROJECT_COMPLETED, PROJECT_FAILED, PROJECT_CANCELLED)),
    ).order_by(Event.id))).all()
    estimated = sum(row.estimate for row in history if type(row.estimate) is int and row.estimate > 0)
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
        project, tasks, await _with_usage(db, project_id, runs), estimated=estimated,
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
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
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
        total_duration_ms=duration_ms,
        runs=runs,
    )


def _utc(value: datetime) -> datetime:
    # SQLite returns naive UTC datetimes, PostgreSQL returns aware ones.
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _check_project_version(project: Project, expected: datetime | None):
    if expected is not None and _utc(project.updated_at) != _utc(expected):
        raise HTTPException(409, "项目信息已变化，本次操作未执行。请核对最新信息后重试。")


@router.patch("/{project_id}", response_model=ProjectOut, dependencies=[Depends(_exclusive_workspace)])
async def update_project(project_id: str, body: ProjectUpdate, request: Request,
                         expected_updated_at: datetime | None = None):
    async with request.app.state.project_run_lock:
        if project_id in request.app.state.project_runs:
            raise HTTPException(409, "项目正在运行中，无法编辑")

        async with database.async_session_factory() as db:
            project = await db.get(Project, project_id)
            if not project:
                raise HTTPException(404, "Project not found")
            _check_project_version(project, expected_updated_at)
            if project.status in ACTIVE_PROJECT_STATUSES:
                raise HTTPException(409, "项目正在运行中，无法编辑")

            if body.skill_ids is not None:
                try:
                    validate_skill_ids(body.skill_ids)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc

            if body.name is not None:
                clean_name = body.name.strip()
                if not clean_name:
                    raise HTTPException(422, "项目名称不能为空")
                project.name = clean_name

            if body.requirement is not None:
                clean_req = body.requirement.strip()
                if not clean_req:
                    raise HTTPException(422, "项目需求不能为空")
                if project.status != ProjectStatus.PLANNING and clean_req != project.requirement:
                    raise HTTPException(409, "已运行过的项目请使用「继续迭代」修改需求")
                project.requirement = clean_req

            if body.description is not None:
                project.description = body.description

            if body.skill_ids is not None:
                project.config = {**(project.config or {}), "skill_ids": body.skill_ids}

            if project.status == ProjectStatus.PLANNING and (body.name is not None or body.requirement is not None):
                pm_task = await db.scalar(
                    select(Task).where(
                        Task.project_id == project_id,
                        Task.agent_role == AgentRole.PM,
                        Task.status == TaskStatus.PENDING,
                    ).order_by(Task.created_at)
                )
                if pm_task is not None:
                    pm_task.description = f"分析需求：{project.requirement[:200]}"
                    pm_task.input_data = {
                        **(pm_task.input_data or {}),
                        "project_name": project.name,
                        "requirement": project.requirement,
                    }

            project.updated_at = datetime.now(timezone.utc)
            await db.commit()
            await db.refresh(project)
            return project


@router.delete("/{project_id}", dependencies=[Depends(_exclusive_workspace)])
async def delete_project(project_id: str, request: Request, expected_updated_at: datetime | None = None):
    import os
    from sqlalchemy import delete as sa_delete
    from app.models import Event as StoredEvent, TaskDependency

    settings = _get_settings()
    async with request.app.state.project_run_lock:
        if project_id in request.app.state.project_runs:
            raise HTTPException(409, "项目正在运行中，请先取消后再删除")

        async with database.async_session_factory() as db:
            project = await db.get(Project, project_id)
            if not project:
                raise HTTPException(404, "Project not found")
            _check_project_version(project, expected_updated_at)
            if project.status in ACTIVE_PROJECT_STATUSES:
                raise HTTPException(409, "项目正在运行中，请先取消后再删除")

            workspace_path = project.workspace_path
            task_ids = list(await db.scalars(select(Task.id).where(Task.project_id == project_id)))
            if task_ids:
                await db.execute(sa_delete(TaskDependency).where(TaskDependency.task_id.in_(task_ids)))
            await db.execute(sa_delete(AgentRun).where(AgentRun.project_id == project_id))
            await db.execute(sa_delete(StoredEvent).where(StoredEvent.project_id == project_id))
            await db.execute(sa_delete(Task).where(Task.project_id == project_id))
            await db.delete(project)
            await db.commit()

    from app.services.preview_runner import preview_runner
    await preview_runner.stop(project_id)

    # 仅安全清理位于配置 workspace_root/projects/<project_id> 内的目录
    configured = Path(os.path.abspath(settings.workspace_root))
    base = configured.resolve()
    relative = Path("projects") / project_id
    target = Path(os.path.abspath(workspace_path))
    if target in (configured / relative, base / relative) and target.exists() and target.resolve() == base / relative:
        shutil.rmtree(target, ignore_errors=True)
    return {"status": "deleted", "project_id": project_id}


# ---------- 成果文件与历史版本 ----------

@router.get("/{project_id}/artifacts")
async def list_artifacts(project_id: str, db: AsyncSession = Depends(get_db)):
    return await _artifacts(project_id, db, "list")


@router.get("/{project_id}/artifacts/file")
async def preview_artifact(project_id: str, path: str, db: AsyncSession = Depends(get_db)):
    data = await _artifacts(project_id, db, "preview", path)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


def _file_attachment(path: str, data: bytes) -> Response:
    filename = quote(path.rsplit("/", 1)[-1], safe="")
    return Response(data, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })


@router.get("/{project_id}/artifacts/download")
async def download_artifacts(project_id: str, path: str | None = None, db: AsyncSession = Depends(get_db)):
    if path is not None:
        return _file_attachment(path, await _artifacts(project_id, db, "download", path))
    data = await _artifacts(project_id, db, "zip")
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="project-{project_id}.zip"',
        "Cache-Control": "no-store",
    })


async def _artifacts(project_id, db, mode, path=""):
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    return await run_in_threadpool(
        artifacts.artifacts, _get_settings().workspace_root, project.id, project.workspace_path, mode, path
    )


def _resolve_project_workspace(project: Project) -> Path:
    import os
    settings = _get_settings()
    configured = Path(os.path.abspath(settings.workspace_root))
    base = configured.resolve()
    relative = Path("projects") / project.id
    target = Path(os.path.abspath(project.workspace_path))
    if (target not in (configured / relative, base / relative) or not target.is_dir()
            or target.resolve() != base / relative):
        raise HTTPException(404, "项目工作区不存在")
    return target


async def _delivery_source(db: AsyncSession, project_id: str, seq: int) -> tuple[Path, str]:
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "项目不存在")
    commit = await deliveries.delivery_commit(db, project_id, seq)
    return _resolve_project_workspace(project), commit


async def _delivery_files(db: AsyncSession, project_id: str, seq: int) -> dict[str, bytes]:
    return await deliveries.snapshot(*await _delivery_source(db, project_id, seq))


@router.post("/{project_id}/deliveries/{seq}/fork", response_model=ProjectOut, status_code=201)
async def fork_delivery(project_id: str, seq: int, body: ProjectFork, db: AsyncSession = Depends(get_db)):
    repo, commit = await _delivery_source(db, project_id, seq)
    files = await deliveries.snapshot(repo, commit)
    if not files:
        raise HTTPException(409, "此交付没有可复制的成果文件")
    project = ProjectCreate(
        name=body.name, requirement=body.requirement,
        config={"forked_from": {"project_id": project_id, "seq": seq, "commit": commit}},
    )
    return await _create_workspace_project(project, db, files)


@router.get("/{project_id}/deliveries/{seq}/artifacts")
async def list_delivery_artifacts(project_id: str, seq: int, db: AsyncSession = Depends(get_db)):
    entries = await deliveries.inventory(*await _delivery_source(db, project_id, seq))
    files = [{"path": path, "size": size} for path, (_, size) in entries.items()]
    return JSONResponse({"files": files}, headers={"Cache-Control": "no-store"})


@router.get("/{project_id}/deliveries/{seq}/artifacts/file")
async def preview_delivery_artifact(project_id: str, seq: int, path: str, db: AsyncSession = Depends(get_db)):
    source = await _delivery_source(db, project_id, seq)
    files = await deliveries.snapshot(*source, path=path, preview=True)
    return JSONResponse(artifacts.preview(path, files[path]), headers={"Cache-Control": "no-store"})


@router.get("/{project_id}/deliveries/{seq}/download")
async def download_delivery(
    project_id: str, seq: int, path: str | None = None, db: AsyncSession = Depends(get_db),
):
    source = await _delivery_source(db, project_id, seq)
    files = await deliveries.snapshot(*source, path=path)
    if path is not None:
        return _file_attachment(path, files[path])
    data = await asyncio.to_thread(deliveries.archive, files)
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="project-{project_id}-delivery-{seq}.zip"',
        "Cache-Control": "no-store",
    })


@router.put("/{project_id}/artifacts/file", dependencies=[Depends(_exclusive_workspace)])
async def update_artifact(project_id: str, body: ArtifactUpdateRequest, request: Request):
    path = body.path
    parts = path.split("/")
    if (not artifacts.allowed(parts) or any(p in {".", ".."} for p in parts)
            or "\\" in path or "\x00" in path):
        raise HTTPException(403, "Invalid or excluded artifact path")
    if "\x00" in body.content:
        raise HTTPException(415, "Only UTF-8 text can be edited")
    encoded = body.content.encode("utf-8")
    if len(encoded) > artifacts.MAX_PREVIEW_BYTES:
        raise HTTPException(413, "File exceeds 256 KiB edit limit")

    async with request.app.state.project_run_lock:
        if project_id in request.app.state.project_runs:
            raise HTTPException(409, "项目正在运行中，请先停止后再编辑文件")

        async with database.async_session_factory() as db:
            project = await db.get(Project, project_id)
            if not project:
                raise HTTPException(404, "Project not found")
            if project.status in ACTIVE_PROJECT_STATUSES:
                raise HTTPException(409, "项目正在运行中，请先停止后再编辑文件")

            workspace = _resolve_project_workspace(project)
            try:
                preview = await run_in_threadpool(
                    artifacts.artifacts, _get_settings().workspace_root, project.id, project.workspace_path, "preview", path
                )
            except HTTPException as exc:
                if body.expected_revision is not None and exc.status_code in (404, 413, 415):
                    raise HTTPException(409, "文件已删除或不再可编辑，请检查工作区。") from exc
                raise
            try:
                await run_in_threadpool(
                    workspace_files.write_bytes, workspace, Path(path), encoded, create=False,
                    expected_revision=body.expected_revision or preview["revision"],
                )
            except workspace_files.FileChanged as exc:
                raise HTTPException(409, "文件已变化，请核对最新内容后再保存。") from exc
            except FileNotFoundError as exc:
                raise HTTPException(404, "Artifact file not found") from exc
            except OSError as exc:
                raise HTTPException(403, "Artifact file is not writable") from exc
            return {"path": path, "content": body.content, "size": len(encoded), "revision": sha256(encoded).hexdigest()}


@router.post("/{project_id}/deliveries/{seq}/restore-file", dependencies=[Depends(_exclusive_workspace)])
async def restore_delivery_file(project_id: str, seq: int, body: RestoreFileRequest, request: Request):
    parts = body.path.split("/")
    if (not artifacts.allowed(parts) or any(p in {".", ".."} for p in parts)
            or "\\" in body.path or "\x00" in body.path):
        raise HTTPException(403, "Invalid or excluded artifact path")
    async with request.app.state.project_run_lock:
        if project_id in request.app.state.project_runs:
            raise HTTPException(409, "项目正在运行中，请先停止后再恢复文件")

        async with database.async_session_factory() as db:
            project = await db.get(Project, project_id)
            if not project:
                raise HTTPException(404, "Project not found")
            if project.status in ACTIVE_PROJECT_STATUSES:
                raise HTTPException(409, "项目正在运行中，请先停止后再恢复文件")

            repo, commit = await _delivery_source(db, project_id, seq)
            files = await deliveries.snapshot(repo, commit, path=body.path)
            data = files[body.path]
            try:
                await run_in_threadpool(
                    workspace_files.write_bytes, repo, Path(body.path), data, create=True,
                    expected_revision=body.expected_revision,
                )
            except workspace_files.FileChanged as exc:
                raise HTTPException(409, "对比后工作区文件已变化，请刷新差异后重新确认。") from exc
            except OSError as exc:
                raise HTTPException(403, "无法写入工作区文件") from exc
            return {"status": "restored", "path": body.path, "size": len(data), "seq": seq}


@router.get("/{project_id}/deliveries/{seq}/workspace-diff")
async def diff_workspace(project_id: str, seq: int, db: AsyncSession = Depends(get_db)):
    before = await _delivery_files(db, project_id, seq)
    current = await _artifacts(project_id, db, "snapshot")
    changes = await asyncio.to_thread(deliveries.compare, before, current, workspace=True)
    return JSONResponse(changes, headers={"Cache-Control": "no-store"})


@router.get("/{project_id}/deliveries/{seq}/diff")
async def diff_delivery(
    project_id: str, seq: int, base_seq: int | None = None, db: AsyncSession = Depends(get_db),
):
    if base_seq is not None and base_seq >= seq:
        raise HTTPException(422, "请选择更早的交付记录进行比较")
    after = await _delivery_files(db, project_id, seq)
    before = await _delivery_files(db, project_id, base_seq) if base_seq is not None else {}
    changes = await asyncio.to_thread(deliveries.compare, before, after)
    return JSONResponse(changes, headers={"Cache-Control": "no-store"})


@router.get("/{project_id}/preview/status")
async def preview_status(project_id: str, db: AsyncSession = Depends(get_db)):
    from app.services.preview_runner import preview_runner
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    workspace = _resolve_project_workspace(project)
    return preview_runner.status(project_id, workspace)


@router.post("/{project_id}/preview/start", dependencies=[Depends(_exclusive_workspace)])
async def preview_start(project_id: str, mode: str = "auto", db: AsyncSession = Depends(get_db)):
    from app.services.preview_runner import preview_runner
    if mode not in {"auto", "frontend", "backend", "fullstack"}:
        raise HTTPException(422, "mode 必须为 auto、frontend、backend 或 fullstack")
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    if project.status in ACTIVE_PROJECT_STATUSES:
        raise HTTPException(409, "请等待项目运行结束后再试跑")
    workspace = _resolve_project_workspace(project)
    try:
        return await preview_runner.start(project_id, workspace, mode=mode, python=_get_settings().test_python)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/{project_id}/preview/stop")
async def preview_stop(project_id: str, db: AsyncSession = Depends(get_db)):
    from app.services.preview_runner import preview_runner
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    return await preview_runner.stop(project_id)


# ---------- 运行 / 取消 ----------

@router.post("/{project_id}/run", dependencies=[Depends(_exclusive_workspace)])
async def run_project(project_id: str, request: Request, expected_updated_at: datetime | None = None):
    """原子领取运行资格，再启动后台任务。"""
    from app.agents.registry import ModelConfigurationError, get_registry

    settings = _get_settings()
    async with request.app.state.project_run_lock:
        runs = request.app.state.project_runs
        if project_id in runs:
            raise HTTPException(409, "Project already has an active run")

        async with database.async_session_factory() as db:
            now = datetime.now(timezone.utc)
            claim = update(Project).where(
                Project.id == project_id,
                Project.status.in_([ProjectStatus.PLANNING, ProjectStatus.FAILED, ProjectStatus.CANCELLED]),
            )
            if expected_updated_at is not None:
                claim = claim.where(Project.updated_at == _utc(expected_updated_at))
            result = await db.execute(
                claim.values(status=ProjectStatus.ARCHITECTING, updated_at=now).returning(Project.id)
            )
            if result.scalar_one_or_none() is None:
                project = await db.get(Project, project_id)
                if not project:
                    raise HTTPException(404, "Project not found")
                _check_project_version(project, expected_updated_at)
                raise HTTPException(409, f"Project status is {project.status.value}, cannot run")

            # 先检查配置，再重置任务。配置错误会回滚原子领取，不会排队或消耗模型额度。
            try:
                registry = get_registry()
            except ModelConfigurationError as exc:
                await db.rollback()
                raise HTTPException(503, str(exc)) from exc

            # 重跑保留成功产物，重新排队失败、阻塞或上次未跑完的任务。
            await db.execute(
                update(Task).where(
                    Task.project_id == project_id, Task.status != TaskStatus.SUCCESS,
                ).values(
                    status=TaskStatus.PENDING, retry_count=0, started_at=None, finished_at=None,
                    output_data=None, error=None,
                )
            )
            await db.execute(
                update(AgentRun).where(
                    AgentRun.project_id == project_id, AgentRun.status == RunStatus.RUNNING,
                ).values(status=RunStatus.FAILED, finished_at=now, error="previous run interrupted")
            )
            # 不让旧预览继续占用迭代中的源文件和数据库。
            from app.services.preview_runner import preview_runner
            await preview_runner.stop(project_id)
            orch = Orchestrator(
                project_id, registry, _get_event_bus(), MemoryService(settings.workspace_root), settings,
            )
            await db.commit()

        task = asyncio.create_task(_run_orchestrator(orch, project_id, runs))
        runs[project_id] = (orch, task)
    return {"status": "started", "project_id": project_id}


@router.post("/{project_id}/cancel")
async def cancel_project(project_id: str, request: Request):
    async with request.app.state.project_run_lock:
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


@router.post("/{project_id}/iterate", dependencies=[Depends(_exclusive_workspace)])
async def iterate_project(project_id: str, body: ProjectIterateRequest, request: Request,
                          expected_updated_at: datetime | None = None):
    """在已有项目上追加增量迭代需求，保留 PM/架构产物并重跑编码、测试、审查与交付。"""
    from app.agents.registry import ModelConfigurationError, get_registry

    feedback = body.feedback.strip()
    if not feedback:
        raise HTTPException(422, "迭代需求不能为空")

    settings = _get_settings()
    async with request.app.state.project_run_lock:
        runs = request.app.state.project_runs
        if project_id in runs:
            raise HTTPException(409, "Project already has an active run")

        async with database.async_session_factory() as db:
            now = datetime.now(timezone.utc)
            project = await db.get(Project, project_id)
            if not project:
                raise HTTPException(404, "Project not found")
            _check_project_version(project, expected_updated_at)
            if project.status not in {ProjectStatus.COMPLETED, ProjectStatus.FAILED, ProjectStatus.CANCELLED}:
                raise HTTPException(409, f"Project status is {project.status.value}, cannot iterate")

            try:
                registry = get_registry()
            except ModelConfigurationError as exc:
                raise HTTPException(503, str(exc)) from exc

            cfg = dict(project.config or {})
            iterations = list(cfg.get("iterations") or [])
            iteration_no = len(iterations) + 1
            iterations.append({"round": iteration_no, "feedback": feedback, "ts": now.isoformat()})
            cfg["iterations"] = iterations

            project.requirement = f"{project.requirement}\n\n[迭代需求 #{iteration_no}]\n{feedback}"
            project.config = cfg
            project.status = ProjectStatus.CODING
            project.updated_at = now

            all_tasks = list(await db.scalars(select(Task).where(Task.project_id == project_id)))
            has_downstream = any(t.agent_role != AgentRole.PM for t in all_tasks)
            reset_roles = (
                {AgentRole.BACKEND, AgentRole.FRONTEND, AgentRole.TEST, AgentRole.REVIEW, AgentRole.DEBUG, AgentRole.GIT}
                if has_downstream else {AgentRole.PM}
            )
            await db.execute(
                update(Task).where(
                    Task.project_id == project_id,
                    (Task.agent_role.in_(reset_roles) | (Task.status != TaskStatus.SUCCESS)),
                ).values(
                    status=TaskStatus.PENDING, retry_count=0, started_at=None, finished_at=None,
                    output_data=None, error=None,
                )
            )
            await db.execute(
                update(AgentRun).where(
                    AgentRun.project_id == project_id, AgentRun.status == RunStatus.RUNNING,
                ).values(status=RunStatus.FAILED, finished_at=now, error="previous run interrupted")
            )
            # 不让旧预览继续占用迭代中的源文件和数据库。
            from app.services.preview_runner import preview_runner
            await preview_runner.stop(project_id)
            orch = Orchestrator(
                project_id, registry, _get_event_bus(), MemoryService(settings.workspace_root), settings,
            )
            await db.commit()

        task = asyncio.create_task(_run_orchestrator(orch, project_id, runs))
        runs[project_id] = (orch, task)
    return {"status": "started", "project_id": project_id, "iteration": iteration_no}


@router.post("/{project_id}/publish-github", dependencies=[Depends(_exclusive_workspace)])
async def publish_project_to_github(
    project_id: str, body: GitHubPublishRequest, db: AsyncSession = Depends(get_db),
    expected_updated_at: datetime | None = None,
):
    """通过本机已登录的 GitHub CLI (gh) 将项目成果一键推送到新 GitHub 仓库。"""
    from shutil import which
    from app.services.publish import publish_snapshot

    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    _check_project_version(project, expected_updated_at)
    if project.status != ProjectStatus.COMPLETED:
        raise HTTPException(409, "仅允许发布已交付的项目")
    gh = which("gh")
    if not gh:
        raise HTTPException(503, "请先安装 GitHub CLI 并执行 gh auth login")
    commit = await deliveries.delivery_commit(db, project_id, None)
    if commit:
        files = await deliveries.snapshot(_resolve_project_workspace(project), commit)
        data = await asyncio.to_thread(deliveries.archive, files)
    else:
        data = await _artifacts(project_id, db, "zip")
    repo_url = await publish_snapshot(gh, data, body)
    cfg = dict(project.config or {})
    if repo_url:
        cfg["github_url"] = repo_url
        project.config = cfg
        await db.commit()
    return {"repo_url": repo_url, "repo_name": body.repo_name, "private": body.private, "output": repo_url}


async def _cancel_inactive_project(project_id: str) -> None:
    # 运行锁下没有 Worker。允许重试上次 Worker 已退出但未提交的取消。
    async with _get_event_bus().transaction() as (db, events):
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
    async with _get_event_bus().transaction() as (db, events):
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


# ---------- 辅助 ----------

def _get_settings():
    from app.config import get_settings
    return get_settings()


def _generate_id() -> str:
    from uuid import uuid4
    return uuid4().hex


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

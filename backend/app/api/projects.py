"""项目 API：CRUD + 运行/取消/任务列表/事件流。

Phase 2 提供核心路由；Phase 10 扩展 metrics/git/artifacts。
"""
from __future__ import annotations
import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import database
from app.database import get_db
from app.models import (
    ACTIVE_PROJECT_STATUSES, AgentRole, AgentRun, Project, ProjectStatus, RunStatus, Task, TaskStatus,
)
from app.schemas import (
    AgentRunOut, AgentRunPage, EventOut, GitHubPublishRequest, ProjectCreate, ProjectDetailOut,
    ProjectIterateRequest, ProjectMetricsOut, ProjectOut, TaskOut,
)
from app.services.event_bus import EventBus, Event as BusEvent, EventCommitError, read_project_events
from app.services.event_types import PROJECT_CANCELLED, PROJECT_CREATED, PROJECT_FAILED, TASK_CANCELLED
from app.services.memory import MemoryService
from app.orchestrator import Orchestrator
from app.skills import validate_skill_ids

logger = logging.getLogger("madp.api.projects")

router = APIRouter(prefix="/api/projects", tags=["projects"])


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
    if "skill_ids" in body.config:
        try:
            validate_skill_ids(body.config["skill_ids"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    settings = _get_settings()
    project_id = _generate_id()
    workspace_path = Path(settings.workspace_root) / "projects" / project_id
    (workspace_path / ".agent").mkdir(parents=True, exist_ok=True)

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
        max_retries=settings.task_max_retries,
    )
    db.add(pm_task)
    await db.commit()
    await db.refresh(project)

    # 广播事件
    event_bus = _get_event_bus()
    await event_bus.emit(BusEvent(
        type=PROJECT_CREATED, project_id=project_id,
        payload={"name": body.name, "task_count": 1},
    ))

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
    return {"total": total, "items": items.all()}


@router.get("/{project_id}/events", response_model=list[EventOut])
async def list_events(project_id: str, after_seq: int = 0, db: AsyncSession = Depends(get_db)):
    events = await read_project_events(db, project_id, after_seq)
    return [event.to_dict() for event in events]


@router.get("/{project_id}/metrics", response_model=ProjectMetricsOut)
async def get_project_metrics(project_id: str, db: AsyncSession = Depends(get_db)):
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    result = await db.execute(
        select(AgentRun).where(AgentRun.project_id == project_id).order_by(AgentRun.started_at)
    )
    runs = list(result.scalars().all())
    prompt_tokens = sum(r.prompt_tokens or 0 for r in runs)
    completion_tokens = sum(r.completion_tokens or 0 for r in runs)
    duration_ms = sum(r.duration_ms or 0 for r in runs)
    return ProjectMetricsOut(
        project_id=project_id,
        total_runs=len(runs),
        total_prompt_tokens=prompt_tokens,
        total_completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        total_duration_ms=duration_ms,
        runs=[
            AgentRunOut(
                id=r.id,
                task_id=r.task_id,
                agent_role=r.agent_role,
                status=r.status.value if hasattr(r.status, "value") else str(r.status),
                model=r.model,
                prompt_tokens=r.prompt_tokens or 0,
                completion_tokens=r.completion_tokens or 0,
                duration_ms=r.duration_ms or 0,
                error=r.error,
                started_at=r.started_at,
                finished_at=r.finished_at,
            )
            for r in runs
        ],
    )


@router.delete("/{project_id}")
async def delete_project(project_id: str, request: Request):
    import os
    import shutil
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
    if target in (configured / relative, base / relative) and target.exists() and not target.is_symlink():
        shutil.rmtree(target, ignore_errors=True)
    return {"status": "deleted", "project_id": project_id}


# ---------- 成果（只读）----------

@router.get("/{project_id}/artifacts")
async def list_artifacts(project_id: str, db: AsyncSession = Depends(get_db)):
    return await _artifacts(project_id, db, "list")


@router.get("/{project_id}/artifacts/file")
async def preview_artifact(project_id: str, path: str, db: AsyncSession = Depends(get_db)):
    return await _artifacts(project_id, db, "preview", path)


@router.get("/{project_id}/artifacts/download")
async def download_artifacts(project_id: str, db: AsyncSession = Depends(get_db)):
    from fastapi.responses import Response
    data = await _artifacts(project_id, db, "zip")
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="project-{project_id}.zip"',
        "Cache-Control": "no-store",
    })


async def _artifacts(project_id, db, mode, path=""):
    from starlette.concurrency import run_in_threadpool
    from app.services.artifacts import artifacts
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    return await run_in_threadpool(
        artifacts, _get_settings().workspace_root, project.id, project.workspace_path, mode, path
    )


def _resolve_project_workspace(project: Project) -> Path:
    import os
    settings = _get_settings()
    configured = Path(os.path.abspath(settings.workspace_root))
    base = configured.resolve()
    relative = Path("projects") / project.id
    target = Path(os.path.abspath(project.workspace_path))
    if target not in (configured / relative, base / relative) or not target.is_dir():
        raise HTTPException(404, "项目工作区不存在")
    return target


@router.get("/{project_id}/preview/status")
async def preview_status(project_id: str, db: AsyncSession = Depends(get_db)):
    from app.services.preview_runner import preview_runner
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    workspace = _resolve_project_workspace(project)
    return preview_runner.status(project_id, workspace)


@router.post("/{project_id}/preview/start")
async def preview_start(project_id: str, mode: str = "auto", db: AsyncSession = Depends(get_db)):
    from app.services.preview_runner import preview_runner
    if mode not in {"auto", "frontend", "backend"}:
        raise HTTPException(422, "mode 必须为 auto、frontend 或 backend")
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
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

@router.post("/{project_id}/run")
async def run_project(project_id: str, request: Request):
    """原子领取运行资格，再启动后台任务。"""
    from app.agents.registry import ModelConfigurationError, get_registry

    settings = _get_settings()
    async with request.app.state.project_run_lock:
        runs = request.app.state.project_runs
        if project_id in runs:
            raise HTTPException(409, "Project already has an active run")

        async with database.async_session_factory() as db:
            now = datetime.now(timezone.utc)
            result = await db.execute(
                update(Project).where(
                    Project.id == project_id,
                    Project.status.in_([ProjectStatus.PLANNING, ProjectStatus.FAILED, ProjectStatus.CANCELLED]),
                ).values(status=ProjectStatus.ARCHITECTING, updated_at=now).returning(Project.id)
            )
            if result.scalar_one_or_none() is None:
                project = await db.get(Project, project_id)
                if not project:
                    raise HTTPException(404, "Project not found")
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


@router.post("/{project_id}/iterate")
async def iterate_project(project_id: str, body: ProjectIterateRequest, request: Request):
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
                    Task.agent_role.in_(reset_roles),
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
            orch = Orchestrator(
                project_id, registry, _get_event_bus(), MemoryService(settings.workspace_root), settings,
            )
            await db.commit()

        task = asyncio.create_task(_run_orchestrator(orch, project_id, runs))
        runs[project_id] = (orch, task)
    return {"status": "started", "project_id": project_id, "iteration": iteration_no}


@router.post("/{project_id}/publish-github")
async def publish_project_to_github(
    project_id: str, body: GitHubPublishRequest, db: AsyncSession = Depends(get_db),
):
    """通过本机已登录的 GitHub CLI (gh) 将项目成果一键推送到新 GitHub 仓库。"""
    import os
    from shutil import which
    from app.agents.git import DEFAULT_GITIGNORE, _run_git

    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")

    gh = which("gh")
    if not gh:
        raise HTTPException(503, "本机未安装 GitHub CLI (gh)，请先执行 brew install gh 并登录")

    settings = _get_settings()
    configured = Path(os.path.abspath(settings.workspace_root))
    base = configured.resolve()
    relative = Path("projects") / project_id
    repo_path = Path(os.path.abspath(project.workspace_path))
    if repo_path not in (configured / relative, base / relative) or not repo_path.is_dir():
        raise HTTPException(404, "项目工作区不存在")
    if not (repo_path / "src").exists():
        raise HTTPException(400, "项目尚未生成可推送的源码文件")

    # 确保本机 gh 已登录
    auth_proc = await asyncio.create_subprocess_exec(
        gh, "auth", "status", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    await asyncio.wait_for(auth_proc.communicate(), timeout=5.0)
    if auth_proc.returncode != 0:
        raise HTTPException(503, "GitHub CLI 尚未登录，请先在终端运行 gh auth login")

    # 确保安全 .gitignore 与 git 初始提交
    gitignore = repo_path / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(DEFAULT_GITIGNORE, encoding="utf-8")
    if not (repo_path / ".git").exists():
        code, _, err = await _run_git(["init"], repo_path)
        if code != 0:
            raise HTTPException(500, f"Git 初始化失败：{err[:300]}")
        await _run_git(["config", "user.email", "agent@madp.local"], repo_path)
        await _run_git(["config", "user.name", "MADP Agent"], repo_path)
    await _run_git(["add", "-A"], repo_path)
    _, status_out, _ = await _run_git(["status", "--porcelain"], repo_path)
    if status_out.strip():
        code, _, err = await _run_git(["commit", "-m", f"feat: {project.name} delivered by MADP"], repo_path)
        if code != 0:
            raise HTTPException(500, f"Git 提交失败：{err[:300]}")

    visibility = "--private" if body.private else "--public"
    cmd = [gh, "repo", "create", body.repo_name, visibility, "--source", ".", "--remote", "origin", "--push"]
    if body.description.strip():
        cmd.extend(["--description", body.description.strip()])

    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(repo_path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=45.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        raise HTTPException(504, "推送 GitHub 超时，请检查网络连接后重试")

    output = stdout.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        raise HTTPException(502, f"创建或推送 GitHub 仓库失败：{output[-400:]}")

    import re
    url_match = re.search(r"https://github\.com/[^\s]+", output)
    repo_url = url_match.group(0).rstrip(".") if url_match else ""
    cfg = dict(project.config or {})
    if repo_url:
        cfg["github_url"] = repo_url
        project.config = cfg
        await db.commit()
    return {"repo_url": repo_url, "repo_name": body.repo_name, "private": body.private, "output": output[-400:]}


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

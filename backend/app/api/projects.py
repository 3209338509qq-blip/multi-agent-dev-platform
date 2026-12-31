"""Project workspace creation, editing, version history, previews and publishing."""
from __future__ import annotations

import asyncio
import json
from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import shutil
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app import config, database
from app.api.project_access import check_project_version, exclusive_workspace, require_project, workspace_lock
from app.config import get_settings as _get_settings
from app.database import get_db
from app.models import (
    ACTIVE_PROJECT_STATUSES, AgentRole, AgentRun, Event, GitCommit, Project, ProjectCreation, ProjectStatus,
    Task, TaskDependency, TaskStatus, TestResult,
)
from app.schemas import (
    ArtifactUpdateRequest, GitHubPublishRequest, ProjectCreate, ProjectFork, ProjectOut, ProjectUpdate,
    RestoreFileRequest,
)
from app.services import artifacts, deliveries, workspace_files
from app.services.event_bus import Event as BusEvent, EventCommitError, event_bus
from app.services.event_types import PROJECT_CREATED
from app.services.preview_runner import preview_runner
from app.skills import validate_skill_ids

router = APIRouter(prefix="/api/projects", tags=["projects"])
CreationKey = Annotated[str | None, Header(pattern=r"^[0-9a-f]{32}$")]


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectCreate, *, idempotency_key: CreationKey = None):
    if {"iterations", "github_url", "forked_from"}.intersection(body.config):
        raise HTTPException(422, "迭代历史、交付来源与 GitHub 链接由平台维护")
    return await _create_once(body, idempotency_key)


async def _create_once(
    body: ProjectCreate, idempotency_key: str | None, source: tuple[Path, str] | None = None,
):
    if idempotency_key is None:
        return await _create_workspace_project(body, source)

    # Only serialize retries of this submission. Different projects can still
    # prepare their workspaces concurrently. No requirement text in the receipt.
    payload = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    fingerprint = sha256(payload.encode()).hexdigest()
    async with workspace_lock("create:" + idempotency_key):
        async with database.async_session_factory() as db:
            receipt = await db.get(ProjectCreation, idempotency_key)
            if receipt is not None:
                if receipt.fingerprint != fingerprint:
                    raise HTTPException(409, "本次提交的内容已变化，请核对项目列表和草稿。")
                return await require_project(db, receipt.project_id)
        return await _create_workspace_project(
            body, source, receipt=ProjectCreation(request_id=idempotency_key, fingerprint=fingerprint),
        )


def _validate_creation_skills(body: ProjectCreate) -> None:
    if "skill_ids" in body.config:
        try:
            validate_skill_ids(body.config["skill_ids"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


def _seed_workspace(root: Path, files: dict[str, bytes]):
    (root / ".agent").mkdir()
    for name, data in files.items():
        workspace_files.create_binary(root, Path(name), data)


async def _create_workspace_project(
    body: ProjectCreate, source: tuple[Path, str] | None, *, receipt: ProjectCreation | None = None,
):
    _validate_creation_skills(body)
    files = await deliveries.snapshot(*source) if source else {}
    if source and not files:
        raise HTTPException(409, "此交付没有可复制的成果文件")
    settings = _get_settings()
    project_id = _generate_id()
    workspace_path = Path(settings.workspace_root) / "projects" / project_id
    if workspace_path.parent.is_symlink():
        raise HTTPException(409, "项目目录不能是符号链接")
    try:
        workspace_path.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise HTTPException(409, "无法创建项目目录，请检查工作区及写入权限") from exc
    try:
        await run_in_threadpool(_seed_workspace, workspace_path, files)
        async with event_bus.transaction() as (db, events):
            project = await _insert_project(body, db, project_id, workspace_path, settings.task_max_retries)
            if receipt is not None:
                receipt.project_id = project_id
                db.add(receipt)
            events.append(BusEvent(
                type=PROJECT_CREATED, project_id=project_id,
                payload={"name": body.name, "task_count": 1},
            ))
    except Exception as exc:
        await run_in_threadpool(shutil.rmtree, workspace_path, ignore_errors=True)
        if isinstance(exc, OSError):
            raise HTTPException(409, "无法创建项目文件，请检查磁盘空间、权限及文件名冲突") from exc
        if isinstance(exc, EventCommitError):
            raise HTTPException(503, "无法保存项目和创建记录，请重试") from exc
        raise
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


@router.patch("/{project_id}", response_model=ProjectOut, dependencies=[Depends(exclusive_workspace)])
async def update_project(project_id: str, body: ProjectUpdate, request: Request,
                         expected_updated_at: datetime | None = None):
    if project_id in request.app.state.project_runs:
        raise HTTPException(409, "项目正在运行中，无法编辑")

    async with database.async_session_factory() as db:
        project = await require_project(db, project_id)
        check_project_version(project, expected_updated_at)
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


@router.delete("/{project_id}", dependencies=[Depends(exclusive_workspace)])
async def delete_project(project_id: str, request: Request, expected_updated_at: datetime | None = None):
    import os

    settings = _get_settings()
    if project_id in request.app.state.project_runs:
        raise HTTPException(409, "项目正在运行中，请先取消后再删除")

    async with database.async_session_factory() as db:
        project = await require_project(db, project_id)
        check_project_version(project, expected_updated_at)
        if project.status in ACTIVE_PROJECT_STATUSES:
            raise HTTPException(409, "项目正在运行中，请先取消后再删除")

        workspace_path = project.workspace_path
        task_ids = select(Task.id).where(Task.project_id == project_id)
        await db.execute(delete(TaskDependency).where(TaskDependency.task_id.in_(task_ids)))
        # Existing SQLite workspaces may have foreign-key cascades disabled.
        for model in (AgentRun, Event, TestResult, GitCommit, Task, ProjectCreation, Project):
            key = model.id if model is Project else model.project_id
            await db.execute(delete(model).where(key == project_id))
        await db.commit()

    await preview_runner.stop(project_id)

    # 仅安全清理位于配置 workspace_root/projects/<project_id> 内的目录
    configured = Path(os.path.abspath(settings.workspace_root))
    base = configured.resolve()
    relative = Path("projects") / project_id
    target = Path(os.path.abspath(workspace_path))
    if target in (configured / relative, base / relative) and target.exists() and target.resolve() == base / relative:
        await run_in_threadpool(shutil.rmtree, target, ignore_errors=True)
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


async def _zip_attachment(filename: str, data: bytes, commit: str | None = None) -> Response:
    checksum = await asyncio.to_thread(sha256, data)
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Content-Digest": f"sha-256=:{b64encode(checksum.digest()).decode('ascii')}:",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    if commit is not None:
        headers["X-Delivery-Commit"] = commit
    return Response(data, media_type="application/zip", headers=headers)


@router.get("/{project_id}/artifacts/download")
async def download_artifacts(project_id: str, path: str | None = None, db: AsyncSession = Depends(get_db)):
    if path is not None:
        return _file_attachment(path, await _artifacts(project_id, db, "download", path))
    data = await _artifacts(project_id, db, "zip")
    return await _zip_attachment(f"project-{project_id}.zip", data)


async def _artifacts(project_id, db, mode, path=""):
    project = await require_project(db, project_id)
    workspace_path = project.workspace_path
    # Git and filesystem operations can outlast a whole HTTP request. Once
    # authorized, keep the path/commit, not a connection or a read transaction.
    await db.rollback()
    return await run_in_threadpool(
        artifacts.artifacts, _get_settings().workspace_root, project_id, workspace_path, mode, path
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
    repo = _resolve_project_workspace(project)
    await db.rollback()
    return repo, commit


async def _delivery_files(db: AsyncSession, project_id: str, seq: int) -> dict[str, bytes]:
    return await deliveries.snapshot(*await _delivery_source(db, project_id, seq))


@router.post("/{project_id}/deliveries/{seq}/fork", response_model=ProjectOut, status_code=201)
async def fork_delivery(
    project_id: str, seq: int, body: ProjectFork, db: AsyncSession = Depends(get_db),
    idempotency_key: CreationKey = None,
):
    repo, commit = await _delivery_source(db, project_id, seq)
    project = ProjectCreate(
        name=body.name, requirement=body.requirement,
        config={"forked_from": {"project_id": project_id, "seq": seq, "commit": commit}},
    )
    return await _create_once(project, idempotency_key, (repo, commit))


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
    return await _zip_attachment(f"project-{project_id}-delivery-{seq}.zip", data, source[1])


async def _reserve_workspace_change(db: AsyncSession, project_id: str, expected: datetime) -> None:
    """Invalidate destructive actions from older tabs before publishing a file.

    The caller holds exclusive_workspace. A DB failure must leave the file
    untouched. A later disk error can only require refreshing the project.
    """
    try:
        claimed = await db.scalar(update(Project).where(
            Project.id == project_id, Project.updated_at == expected,
            Project.status.not_in(ACTIVE_PROJECT_STATUSES),
        ).values(updated_at=datetime.now(timezone.utc)).returning(Project.id))
        if not claimed:
            raise HTTPException(409, "项目已变化，请刷新工作区后再操作。")
        await db.commit()
    except SQLAlchemyError as exc:
        raise HTTPException(503, "无法记录项目版本，文件未写入。请稍后重试。") from exc


@router.put("/{project_id}/artifacts/file", dependencies=[Depends(exclusive_workspace)])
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

    if project_id in request.app.state.project_runs:
        raise HTTPException(409, "项目正在运行中，请先停止后再编辑文件")

    async with database.async_session_factory() as db:
        project = await require_project(db, project_id)
        if project.status in ACTIVE_PROJECT_STATUSES:
            raise HTTPException(409, "项目正在运行中，请先停止后再编辑文件")

        workspace = _resolve_project_workspace(project)
        expected = project.updated_at
        try:
            preview = await _artifacts(project_id, db, "preview", path)
        except HTTPException as exc:
            if body.expected_revision is not None and exc.status_code in (404, 413, 415):
                raise HTTPException(409, "文件已删除或不再可编辑，请检查工作区。") from exc
            raise
        if body.expected_revision is not None and body.expected_revision != preview["revision"]:
            raise HTTPException(409, "文件已变化，请核对最新内容后再保存。")
        await _reserve_workspace_change(db, project_id, expected)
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


@router.post("/{project_id}/deliveries/{seq}/restore-file", dependencies=[Depends(exclusive_workspace)])
async def restore_delivery_file(project_id: str, seq: int, body: RestoreFileRequest, request: Request):
    parts = body.path.split("/")
    if (not artifacts.allowed(parts) or any(p in {".", ".."} for p in parts)
            or "\\" in body.path or "\x00" in body.path):
        raise HTTPException(403, "Invalid or excluded artifact path")
    if project_id in request.app.state.project_runs:
        raise HTTPException(409, "项目正在运行中，请先停止后再恢复文件")

    async with database.async_session_factory() as db:
        project = await require_project(db, project_id)
        if project.status in ACTIVE_PROJECT_STATUSES:
            raise HTTPException(409, "项目正在运行中，请先停止后再恢复文件")

        expected = project.updated_at
        repo, commit = await _delivery_source(db, project_id, seq)
        files = await deliveries.snapshot(repo, commit, path=body.path)
        data = files[body.path]
        await _reserve_workspace_change(db, project_id, expected)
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
    base_commit = await deliveries.delivery_commit(db, project_id, base_seq) if base_seq is not None else None
    repo, commit = await _delivery_source(db, project_id, seq)
    changes = await deliveries.compare_commits(repo, commit, base_commit)
    return JSONResponse(changes, headers={"Cache-Control": "no-store"})


_COMPOSE_PREVIEW_MESSAGE = "Compose 未开放试跑端口，请使用 HTML 沙箱预览或下载项目后在本机试跑。"


@router.get("/{project_id}/preview/status")
async def preview_status(project_id: str, db: AsyncSession = Depends(get_db)):
    project = await require_project(db, project_id)
    workspace = _resolve_project_workspace(project)
    if config.IN_COMPOSE:
        return {
            "running": False, "mode": None, "port": None, "url": None,
            "available_modes": [], "disabled_reason": _COMPOSE_PREVIEW_MESSAGE,
        }
    return preview_runner.status(project_id, workspace)


@router.post("/{project_id}/preview/start", dependencies=[Depends(exclusive_workspace)])
async def preview_start(project_id: str, mode: str = "auto", db: AsyncSession = Depends(get_db)):
    if mode not in {"auto", "frontend", "backend", "fullstack"}:
        raise HTTPException(422, "mode 必须为 auto、frontend、backend 或 fullstack")
    project = await require_project(db, project_id)
    if config.IN_COMPOSE:
        raise HTTPException(409, _COMPOSE_PREVIEW_MESSAGE)
    if project.status in ACTIVE_PROJECT_STATUSES:
        raise HTTPException(409, "请等待项目运行结束后再试跑")
    workspace = _resolve_project_workspace(project)
    # Release the read-only connection before dependency installation and process startup.
    await db.rollback()
    try:
        return await preview_runner.start(project_id, workspace, mode=mode, python=_get_settings().test_python)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/{project_id}/preview/stop")
async def preview_stop(project_id: str, db: AsyncSession = Depends(get_db)):
    await require_project(db, project_id)
    await db.rollback()
    return await preview_runner.stop(project_id)


@router.post("/{project_id}/publish-github", dependencies=[Depends(exclusive_workspace)])
async def publish_project_to_github(
    project_id: str, body: GitHubPublishRequest, db: AsyncSession = Depends(get_db),
    expected_updated_at: datetime | None = None,
):
    """通过本机已登录的 GitHub CLI (gh) 将项目成果一键推送到新 GitHub 仓库。"""
    from shutil import which
    from app.services.publish import publish_snapshot

    project = await require_project(db, project_id)
    check_project_version(project, expected_updated_at)
    if project.status != ProjectStatus.COMPLETED:
        raise HTTPException(409, "仅允许发布已交付的项目")
    gh = which("gh")
    if not gh:
        raise HTTPException(503, "请先安装 GitHub CLI 并执行 gh auth login")
    commit = await deliveries.delivery_commit(db, project_id, None)
    if commit:
        repo = _resolve_project_workspace(project)
        await db.rollback()
        files = await deliveries.snapshot(repo, commit)
        data = await asyncio.to_thread(deliveries.archive, files)
    else:
        data = await _artifacts(project_id, db, "zip")
    repo_url = await publish_snapshot(gh, data, body)
    if repo_url:
        # Re-read after the external command. The workspace lock is still held.
        project = await require_project(db, project_id)
        project.config = {**(project.config or {}), "github_url": repo_url}
        await db.commit()
    return {"repo_url": repo_url, "repo_name": body.repo_name, "private": body.private, "output": repo_url}


def _generate_id() -> str:
    from uuid import uuid4
    return uuid4().hex

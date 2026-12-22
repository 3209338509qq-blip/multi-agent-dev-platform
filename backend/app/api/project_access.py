"""Single-process coordination for operations on one project workspace."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from weakref import WeakValueDictionary

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Project

# Waiters and holders keep the lock alive. Idle projects leave no registry entry.
_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def workspace_lock(project_id: str) -> asyncio.Lock:
    return _locks.setdefault(project_id, asyncio.Lock())


async def exclusive_workspace(project_id: str):
    lock = workspace_lock(project_id)
    if lock.locked():
        raise HTTPException(409, "当前项目正在处理另一项操作，请稍后重试")
    async with lock:
        yield


async def require_project(db: AsyncSession, project_id: str) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "Project not found")
    return project


def utc(value: datetime) -> datetime:
    # SQLite drops the timezone from UTC values. PostgreSQL returns aware datetimes.
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def check_project_version(project: Project, expected: datetime | None) -> None:
    if expected is not None and utc(project.updated_at) != utc(expected):
        raise HTTPException(409, "项目信息已变化，本次操作未执行。请核对最新信息后重试。")

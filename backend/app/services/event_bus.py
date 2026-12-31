"""进程内事件发布与数据库事件读写。"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event as StoredEvent

logger = logging.getLogger("madp.event_bus")
EVENT_PAGE_SIZE = 500
# The REST and browser socket protocols both use exact JS integer cursors.
MAX_EVENT_CURSOR = (1 << 53) - 1


@dataclass
class Event:
    type: str
    project_id: str
    task_id: str | None = None
    run_id: str | None = None
    payload: dict[str, Any] | None = None
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    seq: int = 0

    def to_dict(self) -> dict[str, Any]:
        timestamp = self.ts if self.ts.tzinfo else self.ts.replace(tzinfo=timezone.utc)
        return {
            "type": self.type,
            "project_id": self.project_id,
            "task_id": self.task_id,
            "run_id": self.run_id,
            "payload": {**(self.payload or {}), "seq": self.seq},
            "ts": timestamp.isoformat(),
            "seq": self.seq,
        }


async def store_project_event(db: AsyncSession, event: Event) -> int:
    row = StoredEvent(
        project_id=event.project_id,
        task_id=event.task_id,
        run_id=event.run_id,
        type=event.type,
        payload=event.payload,
        ts=event.ts,
    )
    db.add(row)
    await db.flush()
    row.seq = row.id
    return row.id


async def read_project_events(db: AsyncSession, project_id: str, after_seq: int = 0) -> list[Event]:
    """用持久化主键作为游标，旧记录也能按同一规则续传。"""
    result = await db.scalars(
        select(StoredEvent).where(
            StoredEvent.project_id == project_id,
            StoredEvent.id >= after_seq,
        ).order_by(StoredEvent.id).limit(EVENT_PAGE_SIZE)
    )
    return [
        Event(
            type=row.type, project_id=row.project_id, task_id=row.task_id, run_id=row.run_id,
            payload=row.payload, ts=row.ts, seq=row.id,
        )
        for row in result
    ]


Subscriber = Callable[[Event], Awaitable[None] | None]

class EventCommitError(RuntimeError):
    """事件批次未能和对应状态一起提交。"""


class EventBus:
    def __init__(self) -> None:
        self._subscribers: list[Subscriber] = []
        self._project_events: dict[str, list[Event]] = {}
        self._persist = False
        self._persist_lock = asyncio.Lock()

    def set_persistence(self, enabled: bool) -> None:
        self._persist = enabled
        self._persist_lock = asyncio.Lock()

    def subscribe(self, fn: Subscriber) -> None:
        self._subscribers.append(fn)

    def unsubscribe(self, fn: Subscriber) -> None:
        self._subscribers.remove(fn)

    async def emit(self, event: Event) -> None:
        if self._persist:
            try:
                async with self.transaction() as (_, events):
                    events.append(event)
            except EventCommitError:
                logger.exception("event persist failed: %s", event.type)
        else:
            await self._publish(event)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[tuple[AsyncSession, list[Event]]]:
        """先获取事件锁再写库，状态和事件一次提交，提交后通知订阅者。"""
        from app import database

        events: list[Event] = []
        async with self._persist_lock:
            async with database.async_session_factory() as db:
                yield db, events
                try:
                    for event in events:
                        event.seq = await store_project_event(db, event)
                    await db.commit()
                except Exception as exc:
                    raise EventCommitError("could not commit project events") from exc
        for event in events:
            await self._publish(event)

    async def _publish(self, event: Event) -> None:
        if not self._persist:
            events = self._project_events.setdefault(event.project_id, [])
            event.seq = len(events) + 1
            events.append(event)

        event.payload = {**(event.payload or {}), "seq": event.seq}
        for sub in tuple(self._subscribers):
            try:
                result = sub(event)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.exception("subscriber failed for event %s", event.type)

    def get_project_events(self, project_id: str, after_seq: int = 0) -> list[Event]:
        events = self._project_events.get(project_id, [])
        return [event for event in events if event.seq >= after_seq]


event_bus = EventBus()

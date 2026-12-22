"""Bounded dependency checks for deployment probes. Never expose connection details."""
import asyncio
from collections.abc import Awaitable, Callable

from redis.asyncio import Redis
from sqlalchemy import text

from app import database
from app.config import get_settings


async def _database_ready() -> bool:
    async with database.async_session_factory() as session:
        return await session.scalar(text("SELECT 1")) == 1


async def _redis_ready() -> bool:
    async with Redis.from_url(get_settings().redis_url, socket_connect_timeout=1, socket_timeout=1) as client:
        return await client.ping()


async def _probe(check: Callable[[], Awaitable[bool]]) -> str:
    try:
        async with asyncio.timeout(2):
            return "ok" if await check() else "error"
    except Exception:
        return "error"


async def check_dependencies() -> dict[str, str]:
    if not get_settings().redis_url:
        return {"database": await _probe(_database_ready), "redis": "disabled"}
    db, redis = await asyncio.gather(_probe(_database_ready), _probe(_redis_ready))
    return {"database": db, "redis": redis}

"""Background job queue. Local mode runs jobs as asyncio tasks in the API process; cloud
mode sends them to arq workers through Redis. Jobs for the same run never overlap."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from atlas.core.logging import get_logger

log = get_logger("atlas.queue")
Handler = Callable[[dict[str, Any]], Awaitable[None]]


class JobQueue(Protocol):
    async def enqueue(self, job: dict[str, Any], *, wait: bool = False) -> None:
        """Run a job in the background; with `wait`, return once it's done."""


class InProcessQueue:
    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    async def _run(self, job: dict[str, Any]) -> None:
        lock = self._locks.setdefault(str(job.get("key", "")), asyncio.Lock())
        async with lock:
            try:
                await self.handler(job)
            except Exception:  # a failing job must not kill the server
                log.exception("job %s failed", job.get("type"))

    async def enqueue(self, job: dict[str, Any], *, wait: bool = False) -> None:
        """Run a job as a task in this process (or now, with `wait`). Jobs for the same run take turns."""
        if wait:
            await self._run(job)
            return
        task = asyncio.create_task(self._run(job))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Wait for every job still running."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


class ArqQueue:
    """Cloud mode. `wait=True` is ignored: callers poll the run instead."""

    def __init__(self, redis_url: str) -> None:
        self.redis_url = redis_url
        self._pool: Any = None

    async def enqueue(self, job: dict[str, Any], *, wait: bool = False) -> None:
        """Send a job to the workers through Redis."""
        from arq import create_pool
        from arq.connections import RedisSettings
        if self._pool is None:
            self._pool = await create_pool(RedisSettings.from_dsn(self.redis_url))
        await self._pool.enqueue_job("process_job", job, _job_id=job.get("job_id"))

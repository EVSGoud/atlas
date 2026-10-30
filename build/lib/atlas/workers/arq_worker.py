"""Cloud-mode worker: `atlas worker` (or `arq atlas.workers.arq_worker.WorkerSettings`)."""
from __future__ import annotations

from typing import Any

from arq.connections import RedisSettings

from atlas.container import Container
from atlas.core.config import get_settings
from atlas.core.logging import setup_logging


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_json)
    c = Container(settings, plugins=settings.plugins)
    await c.startup()
    ctx["c"] = c


async def shutdown(ctx: dict[str, Any]) -> None:
    await ctx["c"].shutdown()


async def process_job(ctx: dict[str, Any], job: dict[str, Any]) -> None:
    await ctx["c"].assistant.handle_job(job)


class WorkerSettings:
    functions = [process_job]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 20
    job_timeout = 600

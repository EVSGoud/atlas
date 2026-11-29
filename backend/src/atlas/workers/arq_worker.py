"""Cloud-mode worker: `atlas worker` (or `arq atlas.workers.arq_worker.WorkerSettings`)."""
from __future__ import annotations

from typing import Any

from arq import Retry, cron
from arq.connections import RedisSettings

from atlas.container import Container
from atlas.core.config import get_settings
from atlas.core.logging import setup_logging


async def startup(ctx: dict[str, Any]) -> None:
    """Start a worker: logging, and a container with its plugins."""
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_json)
    c = Container(settings, plugins=settings.plugins)
    await c.startup()
    ctx["c"] = c


async def shutdown(ctx: dict[str, Any]) -> None:
    """Stop a worker's container."""
    await ctx["c"].shutdown()


async def process_job(ctx: dict[str, Any], job: dict[str, Any]) -> None:
    """Run one job from the queue. A run's job delivered again after a worker died is skipped: the sweep picks the run
    up from its last save."""
    if "run_id" in job and ctx.get("job_try", 1) > 1:
        return                         # redelivered after a worker died: the sweep picks up from the last save
    try:
        await ctx["c"].handle_job(job)
    except Exception as e:
        if job.get("type") == "email" and ctx.get("job_try", 1) < 5:      # SMTP hiccup: back off and retry
            raise Retry(defer=ctx.get("job_try", 1) * 30) from e
        raise


async def purge_expired(ctx: dict[str, Any]) -> None:
    """Hourly: drop expired sessions, refresh tokens and email links."""
    import time

    from atlas.infra.db.repositories import TokenRepo
    async with ctx["c"].db.session() as s:
        await TokenRepo(s).purge_expired(time.time() - 24 * 3600)


async def sweep_runs(ctx: dict[str, Any]) -> None:
    """Every minute: pick up runs whose worker died, and expire runs paused for too long."""
    await ctx["c"].assistant.sweep()


class WorkerSettings:
    functions = [process_job]
    cron_jobs = [cron(purge_expired, minute=7), cron(sweep_runs, second=30)]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 20
    job_timeout = 900

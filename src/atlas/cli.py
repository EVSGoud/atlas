"""`atlas` command line.

    atlas serve            run the API (local mode applies migrations automatically)
    atlas migrate          apply database migrations (cloud deployments run this once per release)
    atlas worker           run a background worker (cloud mode)
    atlas create-admin     create an account from the terminal
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
from typing import Any

from atlas.core.config import get_settings


def alembic_config(url: str) -> Any:
    from alembic.config import Config
    cfg = Config()
    cfg.set_main_option("script_location", "atlas.infra.db:migrations")
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


def migrate(url: str | None = None) -> None:
    from alembic import command
    command.upgrade(alembic_config(url or get_settings().database_url), "head")


def serve(host: str, port: int) -> None:
    import uvicorn

    from atlas.api.app import create_app
    from atlas.container import Container
    from atlas.core.logging import setup_logging

    settings = get_settings()
    setup_logging(settings.log_level, settings.log_json)
    if settings.mode == "local":
        migrate(settings.database_url)
    uvicorn.run(create_app(Container(settings, plugins=settings.plugins)), host=host, port=port)


async def _create_admin(email: str, password: str) -> None:
    from atlas.container import Container
    c = Container(get_settings())
    async with c.db.session() as s:
        print(await c.auth.register(s, email, password))
    await c.db.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="atlas")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8000)
    sub.add_parser("migrate")
    sub.add_parser("worker")
    ca = sub.add_parser("create-admin")
    ca.add_argument("email")
    args = parser.parse_args(argv)
    if args.cmd == "serve":
        serve(args.host, args.port)
    elif args.cmd == "migrate":
        migrate()
        print("database is up to date")
    elif args.cmd == "worker":
        from arq import run_worker

        from atlas.workers.arq_worker import WorkerSettings
        run_worker(WorkerSettings)  # type: ignore[arg-type]
    elif args.cmd == "create-admin":
        asyncio.run(_create_admin(args.email, getpass.getpass("password: ")))


if __name__ == "__main__":
    main()

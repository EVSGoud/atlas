"""Alembic environment: async engine, URL from Atlas settings (or -x url=...)."""
import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from atlas.infra.db.models import Base

config = context.config
if config.config_file_name and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)
target_metadata = Base.metadata


def _url() -> str:
    x = context.get_x_argument(as_dictionary=True)
    if "url" in x:
        return x["url"]
    if config.attributes.get("url"):
        return config.attributes["url"]
    from atlas.core.config import get_settings
    return get_settings().database_url


def _render_item(type_, obj, autogen_context):  # keep our VectorType in generated migrations
    if type_ == "type" and obj.__class__.__name__ == "VectorType":
        autogen_context.imports.add("from atlas.infra.db.types import VectorType")
        return "VectorType()"
    return False


def run_migrations_offline() -> None:
    """Write the migrations as SQL instead of running them (alembic --sql)."""
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True,
                      render_item=_render_item, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


def _do_run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata,
                      render_item=_render_item, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Run the migrations against the database."""
    engine = create_async_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_do_run)
    await engine.dispose()


def _run_online() -> None:
    """Works from a plain CLI and from inside a running event loop (app startup, tests)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(run_migrations_online())
        return
    import threading
    errors: list[BaseException] = []

    def target() -> None:
        try:
            asyncio.run(run_migrations_online())
        except BaseException as e:  # re-raised below in the caller's thread
            errors.append(e)

    t = threading.Thread(target=target)
    t.start()
    t.join()
    if errors:
        raise errors[0]


if context.is_offline_mode():
    run_migrations_offline()
else:
    _run_online()

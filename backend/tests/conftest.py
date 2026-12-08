"""Shared fixtures. Every test gets a freshly migrated SQLite database, so the Alembic migrations run each time."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.cli import migrate
from atlas.container import Container
from atlas.core.config import Settings

os.environ.setdefault("ATLAS_KEYCHAIN", "false")       # tests don't fill the real OS keychain
os.environ.setdefault("ATLAS_DEFAULT_EMBEDDING_PROVIDER", "hashing")   # deterministic, no model download
DEMO_PLUGIN = "examples.flight_delay.world"
PASSWORD = "long-password-1"


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    url = f"sqlite+aiosqlite:///{tmp_path / 'atlas.db'}"
    migrate(url)
    return url


@pytest.fixture
def settings(db_url: str, tmp_path: Path) -> Settings:
    return Settings(single_user=False, data_dir=tmp_path, database_url=db_url)


@pytest.fixture
async def container(settings: Settings) -> AsyncIterator[Container]:
    c = Container(settings, plugins=[DEMO_PLUGIN], retry_delay=0.0)
    await c.startup()
    yield c
    await c.shutdown()


@pytest.fixture
async def client(container: Container) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as cl:
        yield cl


async def signup(client: httpx.AsyncClient, email: str) -> dict[str, Any]:
    r = await client.post("/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    uid = r.json()["user_id"]
    tok = (await client.post("/v1/auth/login", json={"email": email, "password": PASSWORD})).json()
    return {"user_id": uid, "headers": {"Authorization": f"Bearer {tok['access_token']}"},
            "refresh_token": tok["refresh_token"], "access_token": tok["access_token"]}

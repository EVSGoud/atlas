"""Storage: how much room Atlas takes on this computer, the limit and how long things are kept, and a clean-up now."""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, container, scoped
from atlas.container import Container
from atlas.core.errors import Forbidden
from atlas.domain.models import Principal

router = APIRouter(prefix="/storage", tags=["storage"])


class StorageBody(BaseModel):
    limit_mb: int | None = None
    min_free_mb: int | None = None
    details_days: int | None = None
    chats_days: int | None = None
    audit_days: int | None = None
    log_mb: int | None = None


def _admin(p: Principal) -> None:
    if "admin" not in p.scopes:            # one data folder for everyone on this computer: the owner decides
        raise Forbidden("only the owner or an admin can change storage settings")


@router.get("")
async def get_storage(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                      c: Container = Depends(container)) -> dict[str, Any]:
    """GET /v1/storage: the settings, their defaults and ranges, and where the room goes right now."""
    cfg = await c.storage.get(s)
    return c.storage.view(cfg, await c.storage.measure(s, cfg))


@router.put("")
async def put_storage(body: StorageBody, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                      c: Container = Depends(container)) -> dict[str, Any]:
    """PUT /v1/storage: change some settings (owner or admin); the rest stay. Takes effect at once."""
    _admin(p)
    cfg = await c.storage.put(s, body.model_dump())
    return c.storage.view(cfg, await c.storage.measure(s, cfg))


@router.post("/clean")
async def clean_now(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                    c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/storage/clean: run the clean-up now (owner or admin), and say what it removed."""
    _admin(p)
    result = await c.storage.tidy()
    return {**c.storage.view(await c.storage.get(s), result), "cleaned": result["cleaned"]}

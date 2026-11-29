"""First-run setup: what's done (a model, library folders) and whether the person finished the wizard."""
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, container, principal
from atlas.container import Container
from atlas.domain.models import Principal

router = APIRouter(prefix="/setup", tags=["setup"])


@router.get("")
async def status(p: Principal = Depends(principal), s: AsyncSession = DB,
                 c: Container = Depends(container)) -> dict[str, Any]:
    """GET /v1/setup: what first-run setup has done (a model, library folders) and whether it's finished."""
    own_model, platform_model = await c.models.has_own(s, p.user_id), c.models.has_default
    lib = c.library
    return {"completed": await c.setup.is_done(s, p.user_id),
            "model": {"ready": own_model or platform_model, "own": own_model, "platform_default": platform_model},
            "library": {"enabled": lib is not None, "available": bool(lib and not lib.unavailable),
                        "reason": lib.unavailable if lib else "", "folders": len(lib.store.folders) if lib else 0},
            "single_user": bool(c.settings.single_user)}


@router.post("/complete")
async def complete(p: Principal = Depends(principal), s: AsyncSession = DB,
                   c: Container = Depends(container)) -> dict[str, bool]:
    """POST /v1/setup/complete: mark first-run setup as finished."""
    await c.setup.finish(s, p.user_id)
    return {"completed": True}

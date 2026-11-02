"""First-run setup: what's done (a model, library folders) and whether the person finished the wizard."""
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import container, db, principal
from atlas.container import Container
from atlas.domain.models import Principal
from atlas.infra.db.repositories import LlmProfileRepo, MetaRepo

router = APIRouter(prefix="/setup", tags=["setup"])


def _key(p: Principal) -> str:
    return f"setup_done:{p.user_id}"


@router.get("")
async def status(p: Principal = Depends(principal), s: AsyncSession = Depends(db),
                 c: Container = Depends(container)) -> dict[str, Any]:
    own_model = bool(await LlmProfileRepo(s, p.user_id).list())
    platform_model = bool(c.settings.default_llm_provider and c.settings.default_llm_model)
    lib = c.library
    return {"completed": await MetaRepo(s).get(_key(p)) is not None,
            "model": {"ready": own_model or platform_model, "own": own_model, "platform_default": platform_model},
            "library": {"enabled": lib is not None, "available": bool(lib and not lib.unavailable),
                        "reason": lib.unavailable if lib else "", "folders": len(lib.store.folders) if lib else 0},
            "single_user": bool(c.settings.single_user)}


@router.post("/complete")
async def complete(p: Principal = Depends(principal), s: AsyncSession = Depends(db)) -> dict[str, bool]:
    await MetaRepo(s).put(_key(p), "1")
    await s.commit()
    return {"completed": True}

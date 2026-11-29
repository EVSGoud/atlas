"""The caller's speed and cost settings (tools per request, tool descriptions, model tokens per request)."""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, container, scoped
from atlas.container import Container
from atlas.domain.models import Principal

router = APIRouter(prefix="/preferences", tags=["preferences"])


class PreferencesBody(BaseModel):
    tool_budget: int | None = None
    enrich: str | None = None
    max_tokens: int | None = None


@router.get("")
async def get_preferences(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                          c: Container = Depends(container)) -> dict[str, Any]:
    return c.preferences.view(await c.preferences.get(s, p.user_id))


@router.put("")
async def put_preferences(body: PreferencesBody, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                          c: Container = Depends(container)) -> dict[str, Any]:
    return c.preferences.view(await c.preferences.put(s, p.user_id, body.model_dump()))

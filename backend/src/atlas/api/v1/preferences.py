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
    """GET /v1/preferences: this person's speed and cost settings, with the defaults and allowed ranges."""
    return c.preferences.view(await c.preferences.get(s, p.user_id))


@router.put("")
async def put_preferences(body: PreferencesBody, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                          c: Container = Depends(container)) -> dict[str, Any]:
    """PUT /v1/preferences: change some of them; the rest stay as they are."""
    return c.preferences.view(await c.preferences.put(s, p.user_id, body.model_dump()))

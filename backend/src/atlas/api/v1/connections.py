"""The user's app connections (tokens they paste, or Nango-managed OAuth)."""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, container, scoped
from atlas.container import Container
from atlas.core.errors import BadRequest
from atlas.domain.models import Principal

router = APIRouter(prefix="/connections", tags=["connections"])


class ConnectBody(BaseModel):
    token: str | None = Field(default=None, max_length=8000)
    nango_connection_id: str | None = Field(default=None, max_length=200)


@router.get("")
async def list_connections(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                           c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/connections: the apps this person has connected."""
    return await c.connections.list(s, p.user_id)


@router.put("/{auth_ref}")
async def connect(auth_ref: str, body: ConnectBody, p: Principal = Depends(scoped("settings")),
                  s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, str]:
    """PUT /v1/connections/{app}: connect an app with a token, or a Nango connection id."""
    if body.token:
        await c.connections.add_token(s, p.user_id, auth_ref, body.token)
    elif body.nango_connection_id:
        await c.connections.add_nango(s, p.user_id, auth_ref, body.nango_connection_id)
    else:
        raise BadRequest("give a token or a nango_connection_id")
    return {"auth_ref": auth_ref, "status": "connected"}


@router.delete("/{auth_ref}", status_code=204)
async def disconnect(auth_ref: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                     c: Container = Depends(container)) -> None:
    """DELETE /v1/connections/{app}: remove an app's connection."""
    await c.connections.remove(s, p.user_id, auth_ref)

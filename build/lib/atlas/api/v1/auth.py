from typing import Any

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import bearer, container, db, principal
from atlas.container import Container
from atlas.domain.models import Principal

router = APIRouter(prefix="/auth", tags=["auth"])


class Credentials(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=200)


class RefreshBody(BaseModel):
    refresh_token: str


class DeviceBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(default_factory=lambda: ["device:files"])


@router.post("/register", status_code=201)
async def register(body: Credentials, s: AsyncSession = Depends(db), c: Container = Depends(container)) -> dict[str, Any]:
    return await c.auth.register(s, body.email, body.password)


@router.post("/login")
async def login(body: Credentials, s: AsyncSession = Depends(db), c: Container = Depends(container)) -> dict[str, Any]:
    return await c.auth.login(s, body.email, body.password)


@router.post("/refresh")
async def refresh(body: RefreshBody, s: AsyncSession = Depends(db), c: Container = Depends(container)) -> dict[str, Any]:
    return await c.auth.refresh(s, body.refresh_token)


@router.post("/logout")
async def logout(creds: HTTPAuthorizationCredentials | None = Depends(bearer), s: AsyncSession = Depends(db),
                 c: Container = Depends(container)) -> dict[str, str]:
    if creds:
        await c.auth.logout(s, creds.credentials)
    return {"status": "logged out"}


@router.post("/devices", status_code=201)
async def device(body: DeviceBody, p: Principal = Depends(principal), s: AsyncSession = Depends(db),
                 c: Container = Depends(container)) -> dict[str, str]:
    return {"device_token": await c.auth.issue_device_token(s, p.user_id, body.name, body.scopes)}

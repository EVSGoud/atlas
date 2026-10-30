"""Bring-your-own LLM and embedding profiles."""
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import container, db, scoped
from atlas.container import Container
from atlas.domain.models import Principal
from atlas.infra.db.repositories import LlmProfileRepo

router = APIRouter(prefix="/models", tags=["models"])


class ProfileBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    provider: Literal["anthropic", "openai", "openai_compatible", "voyage", "hashing"]
    role: Literal["main", "small", "embedding"]
    model: str = Field(default="", max_length=200)
    api_key: str = Field(default="", max_length=4000)
    base_url: str = Field(default="", max_length=500)
    structured_mode: Literal["tools", "json"] = "tools"
    extra_headers: dict[str, str] = Field(default_factory=dict)
    is_default: bool = True


@router.get("")
async def list_profiles(p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db),
                        c: Container = Depends(container)) -> list[dict[str, Any]]:
    return [c.models.public(r) for r in await LlmProfileRepo(s, p.user_id).list()]


@router.post("", status_code=201)
async def create_profile(body: ProfileBody, p: Principal = Depends(scoped("settings")),
                         s: AsyncSession = Depends(db), c: Container = Depends(container)) -> dict[str, Any]:
    return await c.models.create_profile(s, p.user_id, **body.model_dump())


@router.post("/{profile_id}/test")
async def test_profile(profile_id: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db),
                       c: Container = Depends(container)) -> dict[str, Any]:
    return await c.models.test_profile(s, p.user_id, profile_id)


@router.delete("/{profile_id}", status_code=204)
async def delete_profile(profile_id: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db),
                         c: Container = Depends(container)) -> None:
    await c.models.delete_profile(s, p.user_id, profile_id)

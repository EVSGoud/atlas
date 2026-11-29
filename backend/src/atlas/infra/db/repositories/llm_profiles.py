"""The models a person has set up (provider, model, encrypted key)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select, update

from atlas.core.errors import NotFound
from atlas.infra.db import models as m
from atlas.infra.db.repositories._base import _Owned


class LlmProfileRepo(_Owned):
    async def list(self) -> list[m.LlmProfile]:
        q = select(m.LlmProfile).where(m.LlmProfile.user_id == self.user_id).order_by(m.LlmProfile.created_at)
        return list((await self.s.execute(q)).scalars())

    async def get(self, profile_id: str) -> m.LlmProfile:
        row = await self.s.get(m.LlmProfile, profile_id)
        if row is None or row.user_id != self.user_id:
            raise NotFound("LLM profile not found")
        return row

    async def create(self, **fields: Any) -> m.LlmProfile:
        if fields.get("is_default", True):
            await self.s.execute(update(m.LlmProfile)
                                 .where(m.LlmProfile.user_id == self.user_id, m.LlmProfile.role == fields["role"])
                                 .values(is_default=False))
        row = m.LlmProfile(user_id=self.user_id, **fields)
        self.s.add(row)
        await self.s.flush()
        return row

    async def delete(self, profile_id: str) -> None:
        await self.s.delete(await self.get(profile_id))

    async def default_for(self, role: str) -> m.LlmProfile | None:
        q = (select(m.LlmProfile).where(m.LlmProfile.user_id == self.user_id, m.LlmProfile.role == role)
             .order_by(m.LlmProfile.is_default.desc(), m.LlmProfile.created_at.desc()))
        return (await self.s.execute(q)).scalars().first()

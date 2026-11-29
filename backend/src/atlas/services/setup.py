"""First-run setup: whether the person has finished the wizard (a model, library folders), kept per person."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.infra.db.repositories import MetaRepo


class SetupService:
    @staticmethod
    def _key(user_id: str) -> str:
        return f"setup_done:{user_id}"

    async def is_done(self, s: AsyncSession, user_id: str) -> bool:
        """Whether this person finished first-run setup."""
        return await MetaRepo(s).get(self._key(user_id)) is not None

    async def finish(self, s: AsyncSession, user_id: str) -> None:
        """Mark first-run setup as finished for this person."""
        await MetaRepo(s).put(self._key(user_id), "1")
        await s.commit()

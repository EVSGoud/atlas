"""Shared by the repositories: the base for user-owned data, and the run states that count as unfinished."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

UNFINISHED = ("queued", "planning", "running", "waiting")


class _Owned:
    """Base for repositories scoped to one user."""

    def __init__(self, s: AsyncSession, user_id: str) -> None:
        if not user_id:
            raise ValueError("user-scoped repository needs a user_id")
        self.s, self.user_id = s, user_id

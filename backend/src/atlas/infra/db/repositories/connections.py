"""Connections to apps: a person's credentials, OAuth sign-ins in progress, and the OAuth apps
(providers) Atlas signs in through."""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.infra.db import models as m
from atlas.infra.db.repositories._base import _Owned


class ConnectionRepo(_Owned):
    async def list(self) -> list[m.Connection]:
        """This person's app connections."""
        return list((await self.s.execute(select(m.Connection).where(m.Connection.user_id == self.user_id))).scalars())

    async def upsert(self, auth_ref: str, **fields: Any) -> m.Connection:
        """Add or update this person's connection to an app."""
        q = select(m.Connection).where(m.Connection.user_id == self.user_id, m.Connection.auth_ref == auth_ref)
        row = (await self.s.execute(q)).scalar_one_or_none()
        if row is None:
            row = m.Connection(user_id=self.user_id, auth_ref=auth_ref, **fields)
            self.s.add(row)
        else:
            for k, v in fields.items():
                setattr(row, k, v)
        await self.s.flush()
        return row

    async def delete(self, auth_ref: str) -> None:
        """Delete this person's connection to an app."""
        await self.s.execute(delete(m.Connection).where(m.Connection.user_id == self.user_id,
                                                        m.Connection.auth_ref == auth_ref))

    async def get(self, auth_ref: str) -> m.Connection | None:
        """This person's connection to an app, or None."""
        q = select(m.Connection).where(m.Connection.user_id == self.user_id, m.Connection.auth_ref == auth_ref)
        return (await self.s.execute(q)).scalar_one_or_none()


class OAuthStateRepo(_Owned):
    async def create(self, state: str, auth_ref: str, verifier: str, scopes: str) -> None:
        """Record a sign-in that's starting (its state, PKCE verifier and scopes), to check when the browser comes back."""
        self.s.add(m.OAuthState(state=state, user_id=self.user_id, auth_ref=auth_ref, verifier=verifier, scopes=scopes))
        await self.s.flush()

    @staticmethod
    async def peek(s: AsyncSession, state: str) -> m.OAuthState | None:
        """Which sign-in this was, without using it up (for a callback that came back with an error)."""
        return await s.get(m.OAuthState, state) if state else None

    @staticmethod
    async def consume(s: AsyncSession, state: str, max_age_s: float) -> m.OAuthState | None:
        """Single use and short-lived: a replayed or stale callback finds nothing."""
        row = await s.get(m.OAuthState, state)
        if row is None or row.used or time.time() - row.created_at > max_age_s:
            return None
        row.used = True
        await s.flush()
        return row


class OAuthProviderRepo:
    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def get(self, auth_ref: str) -> m.OAuthProvider | None:
        """How to sign in to an app (its addresses and client), or None."""
        return await self.s.get(m.OAuthProvider, auth_ref)

    async def list(self) -> list[m.OAuthProvider]:
        """Every app sign-in is set up for."""
        return list((await self.s.execute(select(m.OAuthProvider).order_by(m.OAuthProvider.auth_ref))).scalars())

    async def upsert(self, auth_ref: str, **fields: Any) -> m.OAuthProvider:
        """Add or update how to sign in to an app."""
        row = await self.s.get(m.OAuthProvider, auth_ref)
        if row is None:
            row = m.OAuthProvider(auth_ref=auth_ref, **{"authorize_url": "", "token_url": "", **fields})
            self.s.add(row)
        else:
            for k, v in fields.items():
                setattr(row, k, v)
        row.updated_at = time.time()
        await self.s.flush()
        return row

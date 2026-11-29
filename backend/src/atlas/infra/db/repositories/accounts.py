"""Accounts and sign-in: users, password-reset and email tokens, sessions, desktop devices."""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.infra.db import models as m


class UserRepo:
    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def by_email(self, email: str) -> m.User | None:
        """The account with this email, or None."""
        return (await self.s.execute(select(m.User).where(m.User.email == email))).scalar_one_or_none()

    async def by_id(self, user_id: str) -> m.User | None:
        """The account with this id, or None."""
        return await self.s.get(m.User, user_id)

    async def create(self, **fields: Any) -> m.User:
        """Add an account."""
        user = m.User(**fields)
        self.s.add(user)
        await self.s.flush()
        return user

    async def count(self) -> int:
        """How many accounts there are."""
        return len((await self.s.execute(select(m.User.id))).all())

    async def first(self) -> m.User | None:
        """The oldest admin, else the oldest account."""
        q = select(m.User).order_by((m.User.role != "admin"), m.User.created_at).limit(1)
        return (await self.s.execute(q)).scalar_one_or_none()


class TokenRepo:
    """Sign-in sessions, refresh tokens, email links and device tokens. Callers pass hashes only."""

    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    # sessions
    async def add_session(self, user_id: str, **fields: Any) -> m.AuthSession:
        """Start a sign-in session for this account."""
        row = m.AuthSession(user_id=user_id, **fields)
        self.s.add(row)
        await self.s.flush()
        return row

    async def session(self, session_id: str) -> m.AuthSession | None:
        """A sign-in session by id, or None."""
        return await self.s.get(m.AuthSession, session_id)

    async def sessions(self, user_id: str) -> list[m.AuthSession]:
        """This account's live sessions, most recently used first."""
        q = (select(m.AuthSession)
             .where(m.AuthSession.user_id == user_id, m.AuthSession.revoked_at.is_(None),
                    m.AuthSession.expires_at > time.time())
             .order_by(m.AuthSession.last_used_at.desc()))
        return list((await self.s.execute(q)).scalars())

    async def end_sessions(self, user_id: str, reason: str, *, session_id: str | None = None,
                           keep: str | None = None) -> int:
        """End one session (session_id) or all of a user's sessions, optionally keeping one."""
        q = update(m.AuthSession).where(m.AuthSession.user_id == user_id, m.AuthSession.revoked_at.is_(None))
        if session_id:
            q = q.where(m.AuthSession.id == session_id)
        if keep:
            q = q.where(m.AuthSession.id != keep)
        res = await self.s.execute(q.values(revoked_at=time.time(), revoke_reason=reason))
        return int(res.rowcount or 0)  # type: ignore[attr-defined]

    # refresh tokens
    async def add_refresh(self, token_hash: str, session_id: str, user_id: str, expires_at: float) -> None:
        """Store a refresh token (its hash) for a session."""
        self.s.add(m.RefreshToken(token_hash=token_hash, session_id=session_id, user_id=user_id,
                                  expires_at=expires_at))

    async def refresh_token(self, token_hash: str) -> m.RefreshToken | None:
        """A stored refresh token by its hash, or None."""
        return await self.s.get(m.RefreshToken, token_hash)

    async def use_refresh(self, token_hash: str, when: float) -> bool:
        """Marks the token used. Atomic, so two requests racing with one token can't both win."""
        res = await self.s.execute(update(m.RefreshToken)
                                   .where(m.RefreshToken.token_hash == token_hash, m.RefreshToken.used_at.is_(None))
                                   .values(used_at=when))
        return bool(res.rowcount)  # type: ignore[attr-defined]

    async def purge_expired(self, before: float) -> None:
        """Delete refresh tokens, sessions and email tokens that expired before `before`."""
        await self.s.execute(delete(m.RefreshToken).where(m.RefreshToken.expires_at < before))
        await self.s.execute(delete(m.AuthSession).where(m.AuthSession.expires_at < before))
        await self.s.execute(delete(m.EmailToken).where(m.EmailToken.expires_at < before))

    # email links
    async def add_email_token(self, token_hash: str, user_id: str, purpose: str, expires_at: float) -> None:
        """Store an email link's token (its hash); older unused links for the same purpose stop working."""
        await self.s.execute(update(m.EmailToken)                 # a new link replaces older unused ones
                             .where(m.EmailToken.user_id == user_id, m.EmailToken.purpose == purpose,
                                    m.EmailToken.used_at.is_(None))
                             .values(used_at=time.time()))
        self.s.add(m.EmailToken(token_hash=token_hash, user_id=user_id, purpose=purpose, expires_at=expires_at))

    async def use_email_token(self, token_hash: str, purpose: str) -> m.EmailToken | None:
        """Use an email link's token once: the token if it was unused and unexpired, otherwise None."""
        now_ = time.time()
        res = await self.s.execute(update(m.EmailToken)
                                   .where(m.EmailToken.token_hash == token_hash, m.EmailToken.purpose == purpose,
                                          m.EmailToken.used_at.is_(None), m.EmailToken.expires_at > now_)
                                   .values(used_at=now_))
        if not res.rowcount:  # type: ignore[attr-defined]
            return None
        return await self.s.get(m.EmailToken, token_hash)

    # device tokens
    async def add_device(self, token_hash: str, user_id: str, name: str, scopes: list[str]) -> m.Device:
        """Store a device token (its hash), with its name and scopes."""
        row = m.Device(token_hash=token_hash, user_id=user_id, name=name, scopes=scopes)
        self.s.add(row)
        await self.s.flush()
        return row

    async def device(self, token_hash: str) -> m.Device | None:
        """A device token that hasn't been revoked, by its hash, or None."""
        q = select(m.Device).where(m.Device.token_hash == token_hash, m.Device.revoked_at.is_(None))
        return (await self.s.execute(q)).scalar_one_or_none()

    async def devices(self, user_id: str) -> list[m.Device]:
        """This account's device tokens that haven't been revoked."""
        q = (select(m.Device).where(m.Device.user_id == user_id, m.Device.revoked_at.is_(None))
             .order_by(m.Device.created_at))
        return list((await self.s.execute(q)).scalars())

    async def revoke_devices(self, user_id: str, device_id: str | None = None) -> int:
        """Revoke one of this account's device tokens, or all of them; how many were revoked."""
        q = update(m.Device).where(m.Device.user_id == user_id, m.Device.revoked_at.is_(None))
        if device_id:
            q = q.where(m.Device.id == device_id)
        res = await self.s.execute(q.values(revoked_at=time.time()))
        return int(res.rowcount or 0)  # type: ignore[attr-defined]

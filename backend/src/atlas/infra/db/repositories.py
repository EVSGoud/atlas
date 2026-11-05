"""Data access. User-owned data is only reachable through repositories constructed with a
user_id, and every query they run filters on it."""
from __future__ import annotations

import builtins
import time
from typing import Any

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from atlas.core.errors import NotFound
from atlas.infra.db import models as m


class UserRepo:
    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def by_email(self, email: str) -> m.User | None:
        return (await self.s.execute(select(m.User).where(m.User.email == email))).scalar_one_or_none()

    async def by_id(self, user_id: str) -> m.User | None:
        return await self.s.get(m.User, user_id)

    async def create(self, **fields: Any) -> m.User:
        user = m.User(**fields)
        self.s.add(user)
        await self.s.flush()
        return user

    async def count(self) -> int:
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
        row = m.AuthSession(user_id=user_id, **fields)
        self.s.add(row)
        await self.s.flush()
        return row

    async def session(self, session_id: str) -> m.AuthSession | None:
        return await self.s.get(m.AuthSession, session_id)

    async def sessions(self, user_id: str) -> list[m.AuthSession]:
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
        self.s.add(m.RefreshToken(token_hash=token_hash, session_id=session_id, user_id=user_id,
                                  expires_at=expires_at))

    async def refresh_token(self, token_hash: str) -> m.RefreshToken | None:
        return await self.s.get(m.RefreshToken, token_hash)

    async def use_refresh(self, token_hash: str, when: float) -> bool:
        """Marks the token used. Atomic, so two requests racing with one token can't both win."""
        res = await self.s.execute(update(m.RefreshToken)
                                   .where(m.RefreshToken.token_hash == token_hash, m.RefreshToken.used_at.is_(None))
                                   .values(used_at=when))
        return bool(res.rowcount)  # type: ignore[attr-defined]

    async def purge_expired(self, before: float) -> None:
        await self.s.execute(delete(m.RefreshToken).where(m.RefreshToken.expires_at < before))
        await self.s.execute(delete(m.AuthSession).where(m.AuthSession.expires_at < before))
        await self.s.execute(delete(m.EmailToken).where(m.EmailToken.expires_at < before))

    # email links
    async def add_email_token(self, token_hash: str, user_id: str, purpose: str, expires_at: float) -> None:
        await self.s.execute(update(m.EmailToken)                 # a new link replaces older unused ones
                             .where(m.EmailToken.user_id == user_id, m.EmailToken.purpose == purpose,
                                    m.EmailToken.used_at.is_(None))
                             .values(used_at=time.time()))
        self.s.add(m.EmailToken(token_hash=token_hash, user_id=user_id, purpose=purpose, expires_at=expires_at))

    async def use_email_token(self, token_hash: str, purpose: str) -> m.EmailToken | None:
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
        row = m.Device(token_hash=token_hash, user_id=user_id, name=name, scopes=scopes)
        self.s.add(row)
        await self.s.flush()
        return row

    async def device(self, token_hash: str) -> m.Device | None:
        q = select(m.Device).where(m.Device.token_hash == token_hash, m.Device.revoked_at.is_(None))
        return (await self.s.execute(q)).scalar_one_or_none()

    async def devices(self, user_id: str) -> list[m.Device]:
        q = (select(m.Device).where(m.Device.user_id == user_id, m.Device.revoked_at.is_(None))
             .order_by(m.Device.created_at))
        return list((await self.s.execute(q)).scalars())

    async def revoke_devices(self, user_id: str, device_id: str | None = None) -> int:
        q = update(m.Device).where(m.Device.user_id == user_id, m.Device.revoked_at.is_(None))
        if device_id:
            q = q.where(m.Device.id == device_id)
        res = await self.s.execute(q.values(revoked_at=time.time()))
        return int(res.rowcount or 0)  # type: ignore[attr-defined]


class _Owned:
    """Base for repositories scoped to one user."""

    def __init__(self, s: AsyncSession, user_id: str) -> None:
        if not user_id:
            raise ValueError("user-scoped repository needs a user_id")
        self.s, self.user_id = s, user_id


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


class ConnectionRepo(_Owned):
    async def list(self) -> list[m.Connection]:
        return list((await self.s.execute(select(m.Connection).where(m.Connection.user_id == self.user_id))).scalars())

    async def upsert(self, auth_ref: str, **fields: Any) -> m.Connection:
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
        await self.s.execute(delete(m.Connection).where(m.Connection.user_id == self.user_id,
                                                        m.Connection.auth_ref == auth_ref))

    async def get(self, auth_ref: str) -> m.Connection | None:
        q = select(m.Connection).where(m.Connection.user_id == self.user_id, m.Connection.auth_ref == auth_ref)
        return (await self.s.execute(q)).scalar_one_or_none()


class OAuthStateRepo(_Owned):
    async def create(self, state: str, auth_ref: str, verifier: str, scopes: str) -> None:
        self.s.add(m.OAuthState(state=state, user_id=self.user_id, auth_ref=auth_ref, verifier=verifier, scopes=scopes))
        await self.s.flush()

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
        return await self.s.get(m.OAuthProvider, auth_ref)

    async def list(self) -> list[m.OAuthProvider]:
        return list((await self.s.execute(select(m.OAuthProvider).order_by(m.OAuthProvider.auth_ref))).scalars())

    async def upsert(self, auth_ref: str, **fields: Any) -> m.OAuthProvider:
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


class McpServerRepo(_Owned):
    async def list(self) -> list[m.McpServerRow]:
        return list((await self.s.execute(select(m.McpServerRow).where(m.McpServerRow.user_id == self.user_id))).scalars())

    async def get(self, server_id: str) -> m.McpServerRow:
        row = await self.s.get(m.McpServerRow, server_id)
        if row is None or row.user_id != self.user_id:
            raise NotFound("MCP server not found")
        return row

    async def by_app(self, app: str) -> m.McpServerRow | None:
        q = select(m.McpServerRow).where(m.McpServerRow.user_id == self.user_id, m.McpServerRow.app == app)
        return (await self.s.execute(q)).scalar_one_or_none()

    async def create(self, **fields: Any) -> m.McpServerRow:
        row = m.McpServerRow(user_id=self.user_id, **fields)
        self.s.add(row)
        await self.s.flush()
        return row

    async def set_status(self, server_id: str, status: str, error: str = "", report: dict | None = None) -> None:
        row = await self.get(server_id)
        row.status, row.error, row.updated_at = status, error, time.time()
        if report is not None:
            row.report = report

    async def delete(self, server_id: str) -> None:
        await self.s.delete(await self.get(server_id))


class ToolRepo:
    """System tools have owner_id NULL; user tools are only visible to their owner."""

    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def visible(self, user_id: str) -> list[m.ToolRow]:
        disabled = select(m.UserToolSetting.tool_id).where(m.UserToolSetting.user_id == user_id,
                                                           m.UserToolSetting.enabled.is_(False))
        q = (select(m.ToolRow)
             .where(or_(m.ToolRow.owner_id.is_(None), m.ToolRow.owner_id == user_id),
                    m.ToolRow.enabled.is_(True), m.ToolRow.id.not_in(disabled)))
        return list((await self.s.execute(q)).scalars())

    async def find(self, owner_id: str | None, name: str) -> m.ToolRow | None:
        cond = m.ToolRow.owner_id.is_(None) if owner_id is None else m.ToolRow.owner_id == owner_id
        return (await self.s.execute(select(m.ToolRow).where(cond, m.ToolRow.name == name))).scalar_one_or_none()

    async def get_visible(self, user_id: str, tool_id: str) -> m.ToolRow:
        row = await self.s.get(m.ToolRow, tool_id)
        if row is None or row.owner_id not in (None, user_id):
            raise NotFound("tool not found")
        return row

    async def upsert(self, *, owner_id: str | None, name: str, app: str, source: str, card: dict[str, Any],
                     schema_hash: str, server_id: str | None = None) -> tuple[m.ToolRow, bool]:
        """Returns (row, changed). `changed` means views must be rebuilt."""
        row = await self.find(owner_id, name)
        if row is None:
            row = m.ToolRow(owner_id=owner_id, name=name, app=app, source=source, card=card,
                            schema_hash=schema_hash, server_id=server_id)
            self.s.add(row)
            await self.s.flush()
            return row, True
        changed = row.schema_hash != schema_hash or row.card != card
        if changed:
            row.card, row.schema_hash, row.version, row.updated_at = card, schema_hash, row.version + 1, time.time()
        return row, changed

    async def drop_grants(self, owner_id: str | None, name: str) -> None:
        q = delete(m.GrantRow).where(m.GrantRow.tool == name)
        await self.s.execute(q if owner_id is None else q.where(m.GrantRow.user_id == owner_id))

    async def delete_for_server(self, server_id: str) -> None:
        await self.s.execute(delete(m.ToolRow).where(m.ToolRow.server_id == server_id))

    async def set_user_enabled(self, user_id: str, tool_id: str, enabled: bool) -> None:
        await self.get_visible(user_id, tool_id)
        row = await self.s.get(m.UserToolSetting, (user_id, tool_id))
        if row is None:
            self.s.add(m.UserToolSetting(user_id=user_id, tool_id=tool_id, enabled=enabled))
        else:
            row.enabled = enabled

    # ---- views + embeddings ----
    async def replace_views(self, tool_id: str, views: list[tuple[str, str]]) -> list[m.ToolView]:
        await self.s.execute(delete(m.ToolView).where(m.ToolView.tool_id == tool_id))
        rows = [m.ToolView(tool_id=tool_id, kind=k, text=t) for k, t in views]
        self.s.add_all(rows)
        await self.s.flush()
        return rows

    async def views_for(self, tool_ids: list[str]) -> list[m.ToolView]:
        if not tool_ids:
            return []
        return list((await self.s.execute(select(m.ToolView).where(m.ToolView.tool_id.in_(tool_ids)))).scalars())

    async def missing_embeddings(self, tool_ids: list[str], space: str) -> list[m.ToolView]:
        have = select(m.ToolViewEmbedding.view_id).where(m.ToolViewEmbedding.space == space)
        q = select(m.ToolView).where(m.ToolView.tool_id.in_(tool_ids), m.ToolView.id.not_in(have))
        return list((await self.s.execute(q)).scalars())

    async def add_embeddings(self, space: str, items: list[tuple[str, list[float]]]) -> None:
        self.s.add_all([m.ToolViewEmbedding(view_id=v, space=space, vector=vec) for v, vec in items])
        await self.s.flush()


class PolicyRepo(_Owned):
    async def rules(self) -> list[m.PolicyRow]:
        q = select(m.PolicyRow).where(or_(m.PolicyRow.user_id.is_(None), m.PolicyRow.user_id == self.user_id))
        return list((await self.s.execute(q)).scalars())

    async def add_rule(self, rule: dict[str, Any], org: bool = False) -> m.PolicyRow:
        row = m.PolicyRow(user_id=None if org else self.user_id, rule=rule)
        self.s.add(row)
        await self.s.flush()
        return row

    async def delete_rule(self, rule_id: str) -> None:
        row = await self.s.get(m.PolicyRow, rule_id)
        if row is None or row.user_id != self.user_id:      # users can't delete org rules
            raise NotFound("rule not found")
        await self.s.delete(row)

    async def grants(self) -> list[m.GrantRow]:
        return list((await self.s.execute(select(m.GrantRow).where(m.GrantRow.user_id == self.user_id))).scalars())

    async def replace_grants(self, grants: list[dict[str, Any]]) -> None:
        await self.s.execute(delete(m.GrantRow).where(m.GrantRow.user_id == self.user_id))
        self.s.add_all([m.GrantRow(user_id=self.user_id, **g) for g in grants])

    async def add_audit(self, entries: list[dict[str, Any]]) -> None:
        self.s.add_all([m.AuditRow(user_id=self.user_id, tool=e["tool"], effect=e["effect"],
                                   reasons=e["reasons"], context=e["context"]) for e in entries])

    async def audit(self, limit: int = 100) -> list[m.AuditRow]:
        q = (select(m.AuditRow).where(m.AuditRow.user_id == self.user_id)
             .order_by(m.AuditRow.id.desc()).limit(limit))
        return list((await self.s.execute(q)).scalars())


class SessionRepo(_Owned):
    async def get(self, session_id: str) -> m.SessionRow | None:
        row = await self.s.get(m.SessionRow, session_id)
        if row is not None and row.user_id != self.user_id:
            raise NotFound("session not found")
        return row

    async def opened(self, session_id: str, first_message: str) -> None:
        """A message arrived: the chat exists from now on, named after how it started."""
        row = await self.get(session_id)
        if row is None:
            self.s.add(m.SessionRow(id=session_id, user_id=self.user_id, cache={}, title=first_message[:80]))
        else:
            row.updated_at = time.time()

    async def list(self, limit: int = 50) -> builtins.list[m.SessionRow]:
        q = (select(m.SessionRow).where(m.SessionRow.user_id == self.user_id)
             .order_by(m.SessionRow.updated_at.desc()).limit(limit))
        return builtins.list((await self.s.execute(q)).scalars())

    async def save_summary(self, session_id: str, summary: str, until: float) -> None:
        row = await self.get(session_id)
        if row is not None:
            row.summary, row.summarized_until = summary, until

    async def delete(self, session_id: str) -> None:
        await self.s.execute(delete(m.SessionRow).where(m.SessionRow.id == session_id, m.SessionRow.user_id == self.user_id))

    async def get_cache(self, session_id: str) -> dict[str, Any] | None:
        row = await self.s.get(m.SessionRow, session_id)
        if row is None:
            return None
        if row.user_id != self.user_id:
            raise NotFound("session not found")
        return row.cache

    async def save_cache(self, session_id: str, cache: dict[str, Any]) -> None:
        row = await self.s.get(m.SessionRow, session_id)
        if row is None:
            self.s.add(m.SessionRow(id=session_id, user_id=self.user_id, cache=cache))
        elif row.user_id != self.user_id:
            raise NotFound("session not found")
        else:
            row.cache, row.updated_at = cache, time.time()


class RunRepo(_Owned):
    async def get(self, run_id: str) -> m.RunRow:
        row = await self.s.get(m.RunRow, run_id)
        if row is None or row.user_id != self.user_id:
            raise NotFound("run not found")
        return row

    async def create(self, run_id: str, session_id: str, request: str, snapshot: dict[str, Any]) -> m.RunRow:
        row = m.RunRow(id=run_id, user_id=self.user_id, session_id=session_id, request=request,
                       status="queued", snapshot=snapshot)
        self.s.add(row)
        await self.s.flush()
        return row

    async def save(self, run_id: str, status: str, snapshot: dict[str, Any]) -> None:
        row = await self.get(run_id)
        row.status, row.snapshot, row.updated_at = status, snapshot, time.time()

    async def claim(self, run_id: str, was: str, now_is: str) -> bool:
        """Move a run on only if it's still in the state you saw: exactly one job gets to start it."""
        res = await self.s.execute(update(m.RunRow).where(m.RunRow.id == run_id, m.RunRow.status == was)
                                   .values(status=now_is, updated_at=time.time()))
        return bool(res.rowcount)  # type: ignore[attr-defined]

    async def list(self, limit: int = 20) -> list[m.RunRow]:
        q = select(m.RunRow).where(m.RunRow.user_id == self.user_id).order_by(m.RunRow.created_at.desc()).limit(limit)
        return list((await self.s.execute(q)).scalars())

    async def in_session(self, session_id: str, *, after: float = 0.0, limit: int | None = None,
                         latest: int | None = None) -> builtins.list[m.RunRow]:
        """Oldest first: the first `limit`, or the last `latest`."""
        q = select(m.RunRow).where(m.RunRow.user_id == self.user_id, m.RunRow.session_id == session_id,
                                   m.RunRow.created_at > after)
        if latest:
            rows = builtins.list((await self.s.execute(q.order_by(m.RunRow.created_at.desc()).limit(latest))).scalars())
            return rows[::-1]
        return builtins.list((await self.s.execute(q.order_by(m.RunRow.created_at).limit(limit))).scalars())

    async def delete_session(self, session_id: str) -> None:
        await self.s.execute(delete(m.RunRow).where(m.RunRow.user_id == self.user_id, m.RunRow.session_id == session_id))

    async def waiting(self) -> builtins.list[m.RunRow]:
        q = select(m.RunRow).where(m.RunRow.user_id == self.user_id, m.RunRow.status == "waiting")
        return list((await self.s.execute(q)).scalars())


class AuditTrail(_Owned):
    async def add(self, run_id: str | None, session_id: str | None, events: builtins.list[dict[str, Any]]) -> None:
        for e in events:
            detail = {k: v for k, v in e.items() if k not in ("event", "tool")}
            self.s.add(m.AuditEvent(user_id=self.user_id, run_id=run_id, session_id=session_id, event=str(e["event"])[:40],
                                    tool=e.get("tool"), detail=detail))

    async def list(self, *, run_id: str | None = None, everyone: bool = False, limit: int = 200) -> builtins.list[m.AuditEvent]:
        q = select(m.AuditEvent).order_by(m.AuditEvent.id.desc()).limit(limit)
        if not everyone:
            q = q.where(m.AuditEvent.user_id == self.user_id)
        if run_id:
            q = q.where(m.AuditEvent.run_id == run_id)
        return builtins.list((await self.s.execute(q)).scalars())


class RunSweep:
    """Finding runs nobody is working on, across all users. Only the sweeper and job heartbeats use this."""
    ACTIVE = ("queued", "planning", "running")

    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def touch(self, run_id: str) -> None:
        await self.s.execute(update(m.RunRow).where(m.RunRow.id == run_id, m.RunRow.status.in_(self.ACTIVE))
                             .values(updated_at=time.time()))

    async def abandoned(self, before: float) -> list[m.RunRow]:
        q = select(m.RunRow).where(m.RunRow.status.in_(self.ACTIVE), m.RunRow.updated_at <= before)
        return list((await self.s.execute(q)).scalars())

    async def paused(self) -> list[m.RunRow]:
        return list((await self.s.execute(select(m.RunRow).where(m.RunRow.status == "waiting"))).scalars())

    async def take(self, row: m.RunRow, status: str | None = None) -> bool:
        """True for exactly one caller: nothing has touched the row since it was read."""
        res = await self.s.execute(update(m.RunRow).where(m.RunRow.id == row.id, m.RunRow.status == row.status,
                                                          m.RunRow.updated_at == row.updated_at)
                                   .values(status=status or row.status, updated_at=time.time()))
        return bool(res.rowcount)  # type: ignore[attr-defined]


class MemoryRepo(_Owned):
    async def all(self) -> dict[str, Any]:
        rows = (await self.s.execute(select(m.Memory).where(m.Memory.user_id == self.user_id))).scalars()
        return {r.key: r.value for r in rows}

    async def set(self, key: str, value: Any) -> None:
        row = await self.s.get(m.Memory, (self.user_id, key))
        if row is None:
            self.s.add(m.Memory(user_id=self.user_id, key=key, value=value))
        else:
            row.value = value


class MetaRepo:
    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def get(self, key: str) -> str | None:
        row = await self.s.get(m.AppMeta, key)
        return row.value if row else None

    async def put(self, key: str, value: str) -> None:
        row = await self.s.get(m.AppMeta, key)
        if row is None:
            self.s.add(m.AppMeta(key=key, value=value))
        else:
            row.value = value

    async def catalog_version(self) -> int:
        row = await self.s.get(m.AppMeta, "catalog_version")
        return int(row.value) if row else 0

    async def bump_catalog(self) -> int:
        row = await self.s.get(m.AppMeta, "catalog_version")
        if row is None:
            row = m.AppMeta(key="catalog_version", value="0")
            self.s.add(row)
        row.value = str(int(row.value) + 1)
        return int(row.value)


async def seal_existing(s: AsyncSession) -> None:
    """Encrypt rows written before these columns were encrypted. Migrations don't have the key, so this runs at startup;
    once done it finds nothing."""
    for model, columns, plain in (
            (m.RunRow, ("request", "snapshot"), "runs.snapshot NOT LIKE 'enc1:%' OR runs.request NOT LIKE 'enc1:%'"),
            (m.Memory, ("value",), "memories.value NOT LIKE 'enc1:%'"),
            (m.AuditRow, ("reasons",), "audit_log.reasons NOT LIKE 'enc1:%'")):
        for row in (await s.execute(select(model).where(text(plain)))).scalars():
            for column in columns:
                flag_modified(row, column)

"""Chats and runs: sessions, runs and their saved snapshots, step results, the audit trail, the sweep
that finds abandoned runs, and memory."""
from __future__ import annotations

import builtins
import time
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import NotFound
from atlas.infra.db import models as m
from atlas.infra.db.repositories._base import UNFINISHED, _Owned


class SessionRepo(_Owned):
    async def get(self, session_id: str) -> m.SessionRow | None:
        """A chat by id, or None. NotFound if it's someone else's."""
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
        """This person's chats, most recently used first."""
        q = (select(m.SessionRow).where(m.SessionRow.user_id == self.user_id)
             .order_by(m.SessionRow.updated_at.desc()).limit(limit))
        return builtins.list((await self.s.execute(q)).scalars())

    async def save_summary(self, session_id: str, summary: str, until: float) -> None:
        """Store a chat's rolling summary, and up to when it covers."""
        row = await self.get(session_id)
        if row is not None:
            row.summary, row.summarized_until = summary, until

    async def delete(self, session_id: str) -> None:
        """Delete one of this person's chats."""
        await self.s.execute(delete(m.SessionRow).where(m.SessionRow.id == session_id, m.SessionRow.user_id == self.user_id))

    async def get_cache(self, session_id: str) -> dict[str, Any] | None:
        """A chat's tool cache (which tools are loaded for it), or None."""
        row = await self.s.get(m.SessionRow, session_id)
        if row is None:
            return None
        if row.user_id != self.user_id:
            raise NotFound("session not found")
        return row.cache

    async def save_cache(self, session_id: str, cache: dict[str, Any]) -> None:
        """Store a chat's tool cache, creating the chat if needed."""
        row = await self.s.get(m.SessionRow, session_id)
        if row is None:
            self.s.add(m.SessionRow(id=session_id, user_id=self.user_id, cache=cache))
        elif row.user_id != self.user_id:
            raise NotFound("session not found")
        else:
            row.cache, row.updated_at = cache, time.time()


class RunRepo(_Owned):
    async def get(self, run_id: str) -> m.RunRow:
        """A run by id. NotFound if it isn't this person's."""
        row = await self.s.get(m.RunRow, run_id)
        if row is None or row.user_id != self.user_id:
            raise NotFound("run not found")
        return row

    async def create(self, run_id: str, session_id: str, request: str, snapshot: dict[str, Any]) -> m.RunRow:
        """Add a run, queued, with its first snapshot."""
        row = m.RunRow(id=run_id, user_id=self.user_id, session_id=session_id, request=request,
                       status="queued", snapshot=snapshot)
        self.s.add(row)
        await self.s.flush()
        return row

    async def save(self, run_id: str, status: str, snapshot: dict[str, Any]) -> None:
        """Store a run's status and snapshot."""
        row = await self.get(run_id)
        row.status, row.snapshot, row.updated_at = status, snapshot, time.time()

    async def claim(self, run_id: str, was: str, now_is: str) -> bool:
        """Move a run on only if it's still in the state you saw: exactly one job gets to start it."""
        res = await self.s.execute(update(m.RunRow).where(m.RunRow.id == run_id, m.RunRow.status == was)
                                   .values(status=now_is, updated_at=time.time()))
        return bool(res.rowcount)  # type: ignore[attr-defined]

    async def list(self, limit: int = 20) -> list[m.RunRow]:
        """This person's latest runs, newest first."""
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
        """Delete every run of one of this person's chats."""
        await self.s.execute(delete(m.RunRow).where(m.RunRow.user_id == self.user_id, m.RunRow.session_id == session_id))

    async def busy(self, session_id: str) -> m.RunRow | None:
        """A run in this chat that hasn't finished: working, or waiting on the user. A chat does one thing at a time."""
        q = (select(m.RunRow).where(m.RunRow.user_id == self.user_id, m.RunRow.session_id == session_id,
                                    m.RunRow.status.in_(UNFINISHED)).limit(1))
        return (await self.s.execute(q)).scalar_one_or_none()

    async def waiting(self) -> builtins.list[m.RunRow]:
        """This person's runs that are waiting on them."""
        q = select(m.RunRow).where(m.RunRow.user_id == self.user_id, m.RunRow.status == "waiting")
        return list((await self.s.execute(q)).scalars())


class ResultRepo:
    """Large results of a run, by key. Reached only through the run, which is already checked for its owner."""

    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def put(self, run_id: str, key: str, data: Any, digest: str) -> None:
        """Store a large step result of a run outside its snapshot (only rewritten when it changed)."""
        row = await self.s.get(m.RunResult, (run_id, key))
        if row is None:
            self.s.add(m.RunResult(run_id=run_id, key=key, digest=digest, data=data))
        elif row.digest != digest:
            row.data, row.digest = data, digest

    async def all(self, run_id: str) -> dict[str, Any]:
        """A run's stored results, by key."""
        rows = (await self.s.execute(select(m.RunResult).where(m.RunResult.run_id == run_id))).scalars()
        return {r.key: r.data for r in rows}


class AuditTrail(_Owned):
    async def add(self, run_id: str | None, session_id: str | None, events: builtins.list[dict[str, Any]]) -> None:
        """Record events in the audit trail, for a run and chat."""
        for e in events:
            detail = {k: v for k, v in e.items() if k not in ("event", "tool")}
            self.s.add(m.AuditEvent(user_id=self.user_id, run_id=run_id, session_id=session_id, event=str(e["event"])[:40],
                                    tool=e.get("tool"), detail=detail))

    async def list(self, *, run_id: str | None = None, everyone: bool = False, limit: int = 200) -> builtins.list[m.AuditEvent]:
        """Audit events, newest first: this person's, or everyone's; optionally for one run."""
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
        """The run's heartbeat: it's still being worked on."""
        await self.s.execute(update(m.RunRow).where(m.RunRow.id == run_id, m.RunRow.status.in_(self.ACTIVE))
                             .values(updated_at=time.time()))

    async def abandoned(self, before: float) -> list[m.RunRow]:
        """Runs being worked on whose heartbeat stopped before `before`: their worker died."""
        q = select(m.RunRow).where(m.RunRow.status.in_(self.ACTIVE), m.RunRow.updated_at <= before)
        return list((await self.s.execute(q)).scalars())

    async def paused(self) -> list[m.RunRow]:
        """Every run waiting on someone."""
        return list((await self.s.execute(select(m.RunRow).where(m.RunRow.status == "waiting"))).scalars())

    async def take(self, row: m.RunRow, status: str | None = None) -> bool:
        """True for exactly one caller: nothing has touched the row since it was read."""
        res = await self.s.execute(update(m.RunRow).where(m.RunRow.id == row.id, m.RunRow.status == row.status,
                                                          m.RunRow.updated_at == row.updated_at)
                                   .values(status=status or row.status, updated_at=time.time()))
        return bool(res.rowcount)  # type: ignore[attr-defined]


class MemoryRepo(_Owned):
    async def all(self) -> dict[str, Any]:
        """What Atlas remembers for this person, by key."""
        rows = (await self.s.execute(select(m.Memory).where(m.Memory.user_id == self.user_id))).scalars()
        return {r.key: r.value for r in rows}

    async def set(self, key: str, value: Any) -> None:
        """Remember a value for this person."""
        row = await self.s.get(m.Memory, (self.user_id, key))
        if row is None:
            self.s.add(m.Memory(user_id=self.user_id, key=key, value=value))
        else:
            row.value = value

"""App-wide clean-up queries for the storage service: how much each kind of data takes, and removing what's past
its keep-for date. Like RunSweep, these work across every account on this computer; the storage service decides
what to remove, and nothing here touches a run that hasn't finished."""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.infra.db import models as m
from atlas.infra.db.repositories._base import UNFINISHED

# what an old finished run keeps once its details are cleared: enough to show it in its chat, not to undo or trace it
SLIM_KEYS = ("principal", "reply", "notes", "flags", "errors", "missing", "plan", "state", "tool_calls", "llm_calls")


class Housekeeping:
    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def sizes(self) -> dict[str, int]:
        """Bytes of stored data by kind (the database file itself is a little bigger: indexes and free pages)."""
        async def total(*cols: Any) -> int:
            per_row = sum(func.coalesce(func.length(c), 0) for c in cols)
            return int((await self.s.execute(select(func.coalesce(func.sum(per_row), 0)))).scalar_one())
        return {
            "results": await total(m.RunResult.data),
            "runs": await total(m.RunRow.snapshot, m.RunRow.request),
            "audit": await total(m.AuditEvent.detail) + await total(m.AuditRow.reasons),
            "chats": await total(m.SessionRow.summary, m.SessionRow.title),
        }

    async def slim_runs(self, before: float, limit: int = 500) -> int:
        """Finished runs last changed before `before`: their stored tool results go, and their saved state shrinks to
        what the chat shows (the request, the plan, the reply). Undo and the step-by-step view go with it."""
        rows = (await self.s.execute(
            select(m.RunRow).where(m.RunRow.status.not_in(UNFINISHED), m.RunRow.updated_at < before)
            .order_by(m.RunRow.updated_at).limit(limit))).scalars().all()
        slimmed = 0
        for row in rows:
            snap = row.snapshot or {}
            if snap.get("slim"):
                continue
            row.snapshot = {**{k: snap[k] for k in SLIM_KEYS if k in snap}, "slim": True}
            slimmed += 1
        ids = [r.id for r in rows]
        if ids:
            await self.s.execute(delete(m.RunResult).where(m.RunResult.run_id.in_(ids)))
        return slimmed

    async def old_chats(self, before: float) -> list[tuple[str, str]]:
        """(user id, chat id) of chats untouched since `before` with nothing still working or waiting in them."""
        busy = select(m.RunRow.session_id).where(m.RunRow.status.in_(UNFINISHED))
        rows = (await self.s.execute(select(m.SessionRow.user_id, m.SessionRow.id)
                                     .where(m.SessionRow.updated_at < before, m.SessionRow.id.not_in(busy)))).all()
        return [(r[0], r[1]) for r in rows]

    async def drop_audit(self, before: float) -> int:
        """Audit entries older than `before`."""
        a = await self.s.execute(delete(m.AuditEvent).where(m.AuditEvent.created_at < before))
        b = await self.s.execute(delete(m.AuditRow).where(m.AuditRow.created_at < before))
        return int(a.rowcount or 0) + int(b.rowcount or 0)  # type: ignore[attr-defined]

    async def drop_sign_in_attempts(self, before: float) -> int:
        """Sign-in attempts (OAuth state and PKCE verifier) started before `before`: long finished or abandoned."""
        res = await self.s.execute(delete(m.OAuthState).where(m.OAuthState.created_at < before))
        return int(res.rowcount or 0)  # type: ignore[attr-defined]

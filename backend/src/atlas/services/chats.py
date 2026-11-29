"""Saved chats, as the app lists and reopens them, and the audit trail of what happened in them. (What the planner
recalls of a chat is services/conversation.py; running a request is services/assistant.py.)"""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import Conflict, Forbidden, NotFound
from atlas.infra.db.repositories import AuditTrail, RunRepo, RunSweep, SessionRepo

MAX_RUNS_SHOWN = 100


class ChatService:
    async def of(self, s: AsyncSession, user_id: str) -> list[dict[str, Any]]:
        """This person's chats, newest first, each with a title (the first message, for older chats)."""
        repo, runs = SessionRepo(s, user_id), RunRepo(s, user_id)
        out = []
        for row in await repo.list():
            title = row.title
            if not title:                  # chats from before titles were kept
                first = await runs.in_session(row.id, limit=1)
                if not first:
                    continue
                title = first[0].request[:80]
            out.append({"id": row.id, "title": title, "updated_at": row.updated_at})
        return out

    async def open(self, s: AsyncSession, user_id: str, session_id: str) -> tuple[Any, list[str]]:
        """The chat, and its latest runs' ids, oldest first (the caller shows each run: AssistantService.view)."""
        row = await SessionRepo(s, user_id).get(session_id)
        if row is None:
            raise NotFound("conversation not found")
        runs = await RunRepo(s, user_id).in_session(session_id, latest=MAX_RUNS_SHOWN)
        return row, [r.id for r in runs]

    async def delete(self, s: AsyncSession, user_id: str, session_id: str) -> None:
        """The chat and its runs go. The audit trail stays: that's what it's for."""
        runs = await RunRepo(s, user_id).in_session(session_id)
        if any(r.status in RunSweep.ACTIVE for r in runs):
            raise Conflict("this chat is still working on something")
        await AuditTrail(s, user_id).add(None, session_id, [{"event": "conversation_deleted", "runs": len(runs)}])
        await RunRepo(s, user_id).delete_session(session_id)
        await SessionRepo(s, user_id).delete(session_id)

    async def runs(self, s: AsyncSession, user_id: str) -> list[dict[str, Any]]:
        """Every run this person has sent, newest first."""
        return [{"run_id": r.id, "session_id": r.session_id, "status": r.status, "request": r.request,
                 "created_at": r.created_at} for r in await RunRepo(s, user_id).list()]

    async def audit(self, s: AsyncSession, user_id: str, *, run_id: str | None, everyone: bool, admin: bool,
                    limit: int) -> list[dict[str, Any]]:
        """Newest first. The person's own events; admins can ask for everyone's."""
        if everyone and not admin:
            raise Forbidden("only admins can see everyone's audit trail")
        rows = await AuditTrail(s, user_id).list(run_id=run_id, everyone=everyone, limit=limit)
        return [{"id": r.id, "at": r.created_at, "user_id": r.user_id, "run_id": r.run_id, "session_id": r.session_id,
                 "event": r.event, "tool": r.tool, "detail": r.detail} for r in rows]

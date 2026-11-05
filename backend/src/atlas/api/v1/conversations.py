"""Chats, so the app can list them and show them again, and the audit trail of what happened in them."""
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import container, db, scoped
from atlas.container import Container
from atlas.core.errors import Conflict, Forbidden, NotFound
from atlas.domain.models import Principal
from atlas.infra.db.repositories import AuditTrail, RunRepo, RunSweep, SessionRepo

router = APIRouter(tags=["conversations"])
MAX_RUNS_SHOWN = 100


@router.get("/conversations")
async def list_conversations(p: Principal = Depends(scoped("runs")), s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    repo, runs = SessionRepo(s, p.user_id), RunRepo(s, p.user_id)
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


@router.get("/conversations/{session_id}")
async def get_conversation(session_id: str, p: Principal = Depends(scoped("runs")), c: Container = Depends(container),
                           s: AsyncSession = Depends(db)) -> dict[str, Any]:
    row = await SessionRepo(s, p.user_id).get(session_id)
    if row is None:
        raise NotFound("conversation not found")
    runs = await RunRepo(s, p.user_id).in_session(session_id, latest=MAX_RUNS_SHOWN)
    return {"id": row.id, "title": row.title, "runs": [await c.assistant.view(p, r.id) for r in runs]}


@router.delete("/conversations/{session_id}", status_code=204)
async def delete_conversation(session_id: str, p: Principal = Depends(scoped("runs")), s: AsyncSession = Depends(db)) -> None:
    """The chat and its runs go. The audit trail stays: that's what it's for."""
    runs = await RunRepo(s, p.user_id).in_session(session_id)
    if any(r.status in RunSweep.ACTIVE for r in runs):
        raise Conflict("this chat is still working on something")
    await AuditTrail(s, p.user_id).add(None, session_id, [{"event": "conversation_deleted", "runs": len(runs)}])
    await RunRepo(s, p.user_id).delete_session(session_id)
    await SessionRepo(s, p.user_id).delete(session_id)


@router.get("/audit")
async def audit(run_id: str | None = None, everyone: bool = False, limit: int = Query(200, ge=1, le=1000),
                p: Principal = Depends(scoped("runs")), s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    """Newest first. Your own events; admins can ask for everyone's."""
    if everyone and "admin" not in p.scopes:
        raise Forbidden("only admins can see everyone's audit trail")
    rows = await AuditTrail(s, p.user_id).list(run_id=run_id, everyone=everyone, limit=limit)
    return [{"id": r.id, "at": r.created_at, "user_id": r.user_id, "run_id": r.run_id, "session_id": r.session_id,
             "event": r.event, "tool": r.tool, "detail": r.detail} for r in rows]

"""Chats, so the app can list them and show them again, and the audit trail of what happened in them."""
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, container, scoped
from atlas.container import Container
from atlas.domain.models import Principal

router = APIRouter(tags=["conversations"])


@router.get("/conversations")
async def list_conversations(p: Principal = Depends(scoped("runs")), s: AsyncSession = DB,
                             c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/conversations: this person's chats, newest first."""
    return await c.chats.of(s, p.user_id)


@router.get("/conversations/{session_id}")
async def get_conversation(session_id: str, p: Principal = Depends(scoped("runs")), c: Container = Depends(container),
                           s: AsyncSession = DB) -> dict[str, Any]:
    """GET /v1/conversations/{id}: one chat and its latest runs."""
    row, run_ids = await c.chats.open(s, p.user_id, session_id)
    return {"id": row.id, "title": row.title, "runs": [await c.assistant.view(p, r) for r in run_ids]}


@router.delete("/conversations/{session_id}", status_code=204)
async def delete_conversation(session_id: str, p: Principal = Depends(scoped("runs")), s: AsyncSession = DB,
                              c: Container = Depends(container)) -> None:
    """The chat and its runs go. The audit trail stays: that's what it's for."""
    await c.chats.delete(s, p.user_id, session_id)


@router.get("/audit")
async def audit(run_id: str | None = None, everyone: bool = False, limit: int = Query(200, ge=1, le=1000),
                p: Principal = Depends(scoped("runs")), s: AsyncSession = DB,
                c: Container = Depends(container)) -> list[dict[str, Any]]:
    """Newest first. Your own events; admins can ask for everyone's."""
    return await c.chats.audit(s, p.user_id, run_id=run_id, everyone=everyone, admin="admin" in p.scopes, limit=limit)

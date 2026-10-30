"""Chat and runs. Runs execute in the background: POST /chat returns at once with a run id
(status queued); poll GET /runs/{id}. Pass ?wait=true to block until the run pauses or ends
(handy locally and in tests; ignored by the cloud queue)."""
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import RateLimiter, container, db, limiter, scoped
from atlas.container import Container
from atlas.domain.models import Principal
from atlas.infra.db.repositories import RunRepo

router = APIRouter(tags=["chat"])


class ChatBody(BaseModel):
    session_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    message: str = Field(min_length=1, max_length=8000)


class ApproveBody(BaseModel):
    reject_branches: list[str] = Field(default_factory=list)
    cancel: bool = False
    grant: Literal["session", "always"] | None = None


class AnswerBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/chat")
async def chat(body: ChatBody, wait: bool = False, p: Principal = Depends(scoped("chat")),
               c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    rl.check(p.user_id, "chat")
    return await c.assistant.chat(p, body.session_id, body.message, wait=wait)


@router.get("/runs")
async def list_runs(p: Principal = Depends(scoped("runs")), s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return [{"run_id": r.id, "status": r.status, "request": r.request, "created_at": r.created_at}
            for r in await RunRepo(s, p.user_id).list()]


@router.get("/runs/{run_id}")
async def get_run(run_id: str, p: Principal = Depends(scoped("runs")), c: Container = Depends(container)) -> dict[str, Any]:
    return await c.assistant.view(p, run_id)


@router.get("/runs/{run_id}/trace")
async def get_trace(run_id: str, p: Principal = Depends(scoped("runs")),
                    c: Container = Depends(container)) -> list[dict[str, Any]]:
    return await c.assistant.trace(p, run_id)


@router.post("/runs/{run_id}/approve")
async def approve(run_id: str, body: ApproveBody, wait: bool = False, p: Principal = Depends(scoped("runs")),
                  c: Container = Depends(container)) -> dict[str, Any]:
    return await c.assistant.command(p, run_id, "approve", body.model_dump(), wait=wait)


@router.post("/runs/{run_id}/answer")
async def answer(run_id: str, body: AnswerBody, wait: bool = False, p: Principal = Depends(scoped("runs")),
                 c: Container = Depends(container)) -> dict[str, Any]:
    return await c.assistant.command(p, run_id, "answer", body.model_dump(), wait=wait)


@router.post("/runs/{run_id}/undo")
async def undo(run_id: str, wait: bool = False, p: Principal = Depends(scoped("runs")),
               c: Container = Depends(container)) -> dict[str, Any]:
    return await c.assistant.command(p, run_id, "undo", {}, wait=wait)

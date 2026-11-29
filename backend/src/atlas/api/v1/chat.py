"""Chat and runs. Runs execute in the background: POST /chat returns at once with a run id
(status queued); follow it with GET /runs/{id}/events (server-sent events) or poll GET /runs/{id}.
Pass ?wait=true to block until the run pauses or ends (handy locally and in tests; ignored by the
cloud queue)."""
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, RateLimiter, container, limiter, scoped
from atlas.api.streams import event_stream
from atlas.container import Container
from atlas.domain.models import Principal
from atlas.services.flow import flow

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
    # a tool's own question (a small form): each field's answer, or a no to the whole question
    fields: dict[str, str | int | float | bool] | None = Field(default=None, max_length=20)
    decline: bool = False


@router.post("/chat")
async def chat(body: ChatBody, wait: bool = False, p: Principal = Depends(scoped("chat")),
               c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """POST /v1/chat: send a message. The run starts in the background; the answer is its id and status at once."""
    await rl.check(p.user_id, "chat")
    return await c.assistant.chat(p, body.session_id, body.message, wait=wait)


@router.get("/runs")
async def list_runs(p: Principal = Depends(scoped("runs")), s: AsyncSession = DB,
                    c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/runs: every request this person has sent, newest first."""
    return await c.chats.runs(s, p.user_id)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, p: Principal = Depends(scoped("runs")), c: Container = Depends(container)) -> dict[str, Any]:
    """GET /v1/runs/{id}: one run: its plan, the state of each step, what it's waiting for, and the reply."""
    return await c.assistant.view(p, run_id)


SETTLED = {"done", "partial", "failed", "cancelled", "out_of_scope", "refused", "expired"}


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, request: Request, p: Principal = Depends(scoped("runs")),
                     c: Container = Depends(container)) -> StreamingResponse:
    """The run (and its trace) now and after every change, until it's settled. A run waiting for an
    app sign-in keeps streaming, because it resumes by itself."""
    await c.assistant.view(p, run_id)                # 404 now rather than inside the stream

    async def read() -> dict[str, Any]:
        return {"run": await c.assistant.view(p, run_id), "trace": await c.assistant.trace(p, run_id)}

    def finished(d: dict[str, Any]) -> bool:
        run = d["run"]
        return run["status"] in SETTLED or (run["status"] == "waiting" and run.get("pending", {}).get("kind") != "connect")

    return event_stream(request, read, lambda: c.changes.wait(run_id, 2.0), finished)


@router.get("/runs/{run_id}/flow")
async def get_flow(run_id: str, p: Principal = Depends(scoped("runs")), s: AsyncSession = DB) -> dict[str, Any]:
    """The run as a graph: its steps, what passed between them, and each step's arguments, result and decisions."""
    return await flow(s, p.user_id, run_id)


@router.get("/runs/{run_id}/trace")
async def get_trace(run_id: str, p: Principal = Depends(scoped("runs")),
                    c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/runs/{id}/trace: the run's event log, step by step."""
    return await c.assistant.trace(p, run_id)


@router.post("/runs/{run_id}/approve")
async def approve(run_id: str, body: ApproveBody, wait: bool = False, p: Principal = Depends(scoped("runs")),
                  c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/runs/{id}/approve: approve (or reject, per step or item) what a paused run is waiting to do."""
    return await c.assistant.command(p, run_id, "approve", body.model_dump(), wait=wait)


@router.post("/runs/{run_id}/answer")
async def answer(run_id: str, body: AnswerBody, wait: bool = False, p: Principal = Depends(scoped("runs")),
                 c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/runs/{id}/answer: answer a run's question (Atlas's, or a tool's), or say an app is connected."""
    return await c.assistant.command(p, run_id, "answer", body.model_dump(), wait=wait)


@router.post("/runs/{run_id}/stop")
async def stop(run_id: str, wait: bool = False, p: Principal = Depends(scoped("runs")),
               c: Container = Depends(container)) -> dict[str, Any]:
    """Stop a request that's waiting on you (an approval, a question, a sign-in); what it changed is undone where
    it can be. It frees the chat for a new request."""
    return await c.assistant.command(p, run_id, "stop", {}, wait=wait)


@router.post("/runs/{run_id}/undo")
async def undo(run_id: str, wait: bool = False, p: Principal = Depends(scoped("runs")),
               c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/runs/{id}/undo: undo what a finished run changed, where the tools can."""
    return await c.assistant.command(p, run_id, "undo", {}, wait=wait)

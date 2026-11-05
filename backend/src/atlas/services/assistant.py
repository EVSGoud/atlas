"""Use cases: chat, approve, answer, undo. Each one runs as a background job:

    chat -> (guard input) -> run row "queued" -> job: build user context -> session cache
         -> plan -> execute -> save snapshot (waiting | done | failed)

The snapshot is saved as a run goes, and a call with side effects goes on record before it starts. Running jobs
keep a heartbeat, so the sweeper can tell a dead worker from a slow one and pick the run up from its last save.

A user context contains only that user's tools, policies, credentials, MCP servers and
models; the executor never sees anything else.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import BadRequest, Conflict
from atlas.core.logging import get_logger
from atlas.domain.guardrails.input_guard import check_user_input
from atlas.domain.models import Principal
from atlas.domain.session_cache import SessionToolCache
from atlas.infra.adapters.base import UserVault
from atlas.infra.adapters.http import HttpAdapter
from atlas.infra.adapters.mcp import McpAdapter, McpServer
from atlas.infra.adapters.native import NativeAdapter
from atlas.infra.db.repositories import AuditTrail, McpServerRepo, MemoryRepo, RunRepo, RunSweep, SessionRepo
from atlas.infra.llm.base import LLMError
from atlas.services.conversation import recall
from atlas.services.executor import Run, RunContext
from atlas.services.models import UserModels
from atlas.services.planner import OutOfScope, PlanningError
from atlas.services.search.router import ToolRouter

if TYPE_CHECKING:
    from atlas.container import Container

log = get_logger("atlas.assistant")

HEARTBEAT_S = 30
ABANDONED_S = 120              # a run with no heartbeat for this long has lost its worker
SWEEP_S = 60
MAX_RECOVERIES = 3             # a run that keeps taking its worker down stops being retried


class AssistantService:
    def __init__(self, c: Container) -> None:
        self.c = c

    # ================================================================ context
    async def context(self, s: AsyncSession, principal: Principal, models: UserModels,
                      cache: SessionToolCache | None = None) -> RunContext:
        uid = principal.user_id
        c = self.c
        tools = await c.catalog.toolset(s, uid)
        policy = await c.policies.engine_for(s, uid)
        router = ToolRouter(session=s, index=c.index, tools=tools, embedder=models.embedder, policy=policy,
                            principal=principal, version=await c.catalog.version(s))
        servers = [McpServer(server_id=r.id, owner=uid, url=r.url, auth_ref=r.auth_ref)
                   for r in await McpServerRepo(s, uid).list()]
        if models.llm is None:
            raise BadRequest("no LLM configured: add an LLM profile in settings")
        return RunContext(
            principal=principal, tools=tools, router=router, policy=policy, llm=models.llm,
            adapters={"native": NativeAdapter(c.natives), "http": HttpAdapter(c.http_client), "mcp": McpAdapter(servers)},
            vault=await c.connections.vault(s, uid),
            on_tool_result=cache.record if cache else None)

    # ================================================================ commands (API side)
    async def chat(self, principal: Principal, session_id: str, text: str, *, wait: bool = False) -> dict[str, Any]:
        verdict = check_user_input(text)
        run_id = uuid.uuid4().hex[:16]
        said = verdict.text or text
        async with self.c.db.session() as s:
            uid = principal.user_id
            await SessionRepo(s, uid).opened(session_id, said)                  # also the ownership check
            await RunRepo(s, uid).create(run_id, session_id, said, {"principal": principal.model_dump()})
            await AuditTrail(s, uid).add(run_id, session_id, [{"event": "message", "text": said, "flags": verdict.flags}])
            if not verdict.allowed:    # refused, and kept: it's part of the chat and of the record
                reply = verdict.reason or "I can't help with that."
                await RunRepo(s, uid).save(run_id, "refused", {"reply": reply, "flags": verdict.flags})
                await AuditTrail(s, uid).add(run_id, session_id, [{"event": "refused", "flags": verdict.flags}])
        if not verdict.allowed:
            return await self.view(principal, run_id)
        await self.c.queue.enqueue({"type": "start", "key": run_id, "job_id": f"{run_id}:start",
                                    "run_id": run_id, "principal": principal.model_dump()}, wait=wait)
        return await self.view(principal, run_id)

    async def command(self, principal: Principal, run_id: str, action: str, payload: dict[str, Any],
                      *, wait: bool = False) -> dict[str, Any]:
        if action == "answer":
            verdict = check_user_input(str(payload.get("text", "")))
            if not verdict.allowed:
                raise BadRequest(verdict.reason or "answer refused")
            payload = {**payload, "text": verdict.text}
        async with self.c.db.session() as s:
            row = await RunRepo(s, principal.user_id).get(run_id)
            pending = (row.snapshot or {}).get("pending") or {}
            if action == "approve" and (row.status != "waiting" or pending.get("kind") != "approval"):
                raise Conflict("run is not waiting for approval")
            if action == "answer" and (row.status != "waiting" or pending.get("kind") not in ("question", "connect")):
                raise Conflict("run is not waiting for an answer")
            if action == "undo" and row.status not in ("done", "cancelled", "failed", "expired"):
                raise Conflict("only finished runs can be undone")
            if action != "undo":
                row.status = "running"                       # claim it so a double click can't enqueue twice
        await self.c.queue.enqueue({"type": action, "key": run_id, "job_id": f"{run_id}:{action}:{uuid.uuid4().hex[:6]}",
                                    "run_id": run_id, "principal": principal.model_dump(), "payload": payload},
                                   wait=wait)
        return await self.view(principal, run_id)

    async def view(self, principal: Principal, run_id: str) -> dict[str, Any]:
        async with self.c.db.session() as s:
            row = await RunRepo(s, principal.user_id).get(run_id)
        snap = row.snapshot or {}
        out: dict[str, Any] = {"run_id": row.id, "status": row.status, "request": row.request, "session_id": row.session_id}
        if snap.get("plan"):
            out["goal"] = snap["plan"]["goal"]
            if snap["plan"].get("discovery"):
                out["discovery"] = snap["plan"]["discovery"]
            out["plan"] = [{"id": n["id"], "type": n["type"], "tool": n.get("tool"), "deps": n["deps"],
                            "state": snap.get("state", {}).get(n["id"])} for n in snap["plan"]["nodes"]]
        for key in ("tool_calls", "llm_calls", "notes", "reply", "loaded_tools", "errors", "undo_report",
                    "missing", "discovery", "flags"):
            if snap.get(key):
                out[key] = snap[key]
        out["can_undo"] = any(e.get("status") == "done" and e.get("compensate_tool") for e in snap.get("journal", []))
        if snap.get("pending"):
            p = snap["pending"]
            out["pending"] = {"kind": p["kind"], "node": p["node"], **p["payload"]}
            if row.status == "waiting":
                out["pending"]["expires_at"] = row.updated_at + self._pause_limit(p["kind"])
        return out

    async def trace(self, principal: Principal, run_id: str) -> list[dict[str, Any]]:
        async with self.c.db.session() as s:
            return list(((await RunRepo(s, principal.user_id).get(run_id)).snapshot or {}).get("trace", []))

    # ================================================================ jobs (worker side)
    async def handle_job(self, job: dict[str, Any]) -> None:
        beat = asyncio.create_task(self._heartbeat(job["run_id"])) if "run_id" in job else None
        try:
            await self._handle_job(job)
        finally:                       # failed, refused, out of scope: the live view hears about it too
            if beat:
                beat.cancel()
            if "run_id" in job:
                self.c.changes.notify(job["run_id"])

    async def _heartbeat(self, run_id: str) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            try:
                async with self.c.db.session() as s:
                    await RunSweep(s).touch(run_id)
            except SQLAlchemyError as e:
                log.warning("heartbeat for run %s failed: %s", run_id, e)

    async def _handle_job(self, job: dict[str, Any]) -> None:
        principal = Principal(**job["principal"])
        async with self.c.db.session() as s:
            try:
                if job["type"] == "start":
                    await self._start(s, principal, job["run_id"])
                elif job["type"] == "recover":
                    await self._recover(s, principal, job["run_id"])
                elif job["type"] == "index_mcp":
                    await self._index_mcp(s, principal, job["server_id"])
                else:
                    await self._resume(s, principal, job["run_id"], job["type"], job.get("payload") or {})
            except Exception as e:  # never leave a run stuck in "running"
                if not isinstance(e, (BadRequest, LLMError)):
                    log.exception("job %s for run %s failed", job["type"], job.get("run_id"))
                if "run_id" in job:
                    await s.rollback()
                    row = await RunRepo(s, principal.user_id).get(job["run_id"])
                    snap = dict(row.snapshot or {})
                    snap.update(reply=f"Something went wrong: {e}", errors=[str(e)])
                    await RunRepo(s, principal.user_id).save(job["run_id"], "failed", snap)

    async def _start(self, s: AsyncSession, principal: Principal, run_id: str) -> None:
        c, uid = self.c, principal.user_id
        if not await RunRepo(s, uid).claim(run_id, "queued", "planning"):
            return                     # another job already has it
        await s.commit()
        row = await RunRepo(s, uid).get(run_id)
        c.changes.notify(run_id)
        cache = SessionToolCache.from_dict(await SessionRepo(s, uid).get_cache(row.session_id),
                                           pinned=list(c.pinned), budget=c.settings.tool_budget)
        models = await c.models.for_user(s, uid)
        ctx = await self.context(s, principal, models, cache)
        cache.next_turn()
        recoveries = (row.snapshot or {}).get("recoveries", 0)
        recalled = await recall(s, uid, row.session_id, run_id, ctx.llm)
        query = f"{recalled.last_request} {row.request}".strip()                # "send that to them" names nothing
        fresh = [t.name for t in await ctx.router.search(query, k=c.settings.tool_budget)]
        loaded = cache.assemble(fresh)
        used_apps = {t.app for t in (ctx.tools.get(n) for n in cache.usage) if t}
        memory = await MemoryRepo(s, uid).all()
        await s.commit()                                           # don't hold a write lock while models think
        llm_before = ctx.llm.calls
        try:
            plan = await c.planner.plan(ctx, row.request, memory, loaded=loaded, boost_apps=used_apps,
                                        history=recalled.prompt())
        except OutOfScope as e:
            await AuditTrail(s, uid).add(run_id, row.session_id, [{"event": "out_of_scope", "reply": e.reply()}])
            await RunRepo(s, uid).save(run_id, "out_of_scope", {
                "reply": e.reply(), "loaded_tools": loaded, "discovery": e.discovery,
                "llm_calls": ctx.llm.calls - llm_before,
                "missing": [{"need": g.need, "why": g.why, "closest": g.closest, "blocked": g.blocked} for g in e.gaps]})
            return
        except PlanningError as e:
            await AuditTrail(s, uid).add(run_id, row.session_id, [{"event": "plan_refused", "errors": e.errors}])
            await RunRepo(s, uid).save(run_id, "failed", {"reply": "I couldn't make a safe plan for that.",
                                                         "errors": e.errors, "loaded_tools": loaded})
            return
        run = c.executor.start(principal, plan, row.session_id, memory, run_id=run_id)
        run.llm_calls, run.recoveries = ctx.llm.calls - llm_before, recoveries
        run.audit.append({"event": "plan", "goal": plan.goal, "saw_history": plan.saw_history,
                          "steps": [{"id": n.id, "type": n.type.value, "tool": n.tool, "args": n.args, "deps": n.deps}
                                    for n in plan.nodes]})
        if plan.discovery:
            run.event("discovery", gaps=plan.discovery.get("gaps", []), added=plan.discovery.get("added", []))
            loaded = loaded + [t for t in plan.discovery.get("added", []) if t not in loaded]
        ctx.checkpoint = self._checkpointer({"loaded_tools": loaded})
        await c.executor.advance(run, ctx)
        await self._save(s, run, ctx, cache, extra={"loaded_tools": loaded})

    async def _resume(self, s: AsyncSession, principal: Principal, run_id: str, action: str,
                      payload: dict[str, Any]) -> None:
        c, uid = self.c, principal.user_id
        row = await RunRepo(s, uid).get(run_id)
        run = Run.restore(row.snapshot)
        cache = SessionToolCache.from_dict(await SessionRepo(s, uid).get_cache(row.session_id),
                                           pinned=list(c.pinned), budget=c.settings.tool_budget)
        ctx = await self.context(s, principal, await c.models.for_user(s, uid), cache)
        await s.commit()
        extra: dict[str, Any] = {"loaded_tools": row.snapshot.get("loaded_tools", [])}
        ctx.checkpoint = self._checkpointer(extra)
        if action == "recover":
            run.recoveries += 1
            await c.executor.recover(run, ctx)
        elif action == "approve":
            await c.executor.approve(run, ctx, reject_branches=payload.get("reject_branches") or [],
                                     cancel=bool(payload.get("cancel")), grant=payload.get("grant"))
        elif action == "answer":
            await c.executor.answer(run, ctx, str(payload.get("text", "")))
        elif action == "undo":
            extra["undo_report"] = await c.executor.undo(run, ctx)
        await self._save(s, run, ctx, cache, extra=extra)

    def _checkpointer(self, extra: dict[str, Any]) -> Callable[[Run], Awaitable[None]]:
        """Saves a run mid-flight, in its own session: parallel steps can ask at once, and the job's session is theirs."""
        lock = asyncio.Lock()

        async def save(run: Run) -> None:
            async with lock, self.c.db.session() as s:
                await RunRepo(s, run.principal.user_id).save(run.id, run.status, {**run.snapshot(), **extra})
                await AuditTrail(s, run.principal.user_id).add(run.id, run.session_id, run.drain_audit())
            self.c.changes.notify(run.id)
        return save

    # ================================================================ runs nobody is working on
    def _pause_limit(self, kind: str) -> float:
        return self.c.settings.approval_ttl_s if kind == "approval" else self.c.settings.question_ttl_s

    async def keep_sweeping(self) -> None:
        """Local mode, where runs live and die with this process: everything active at startup was cut off."""
        await self.sweep(abandoned_after=0)
        while True:
            await asyncio.sleep(SWEEP_S)
            await self.sweep()

    async def sweep(self, abandoned_after: float = ABANDONED_S) -> None:
        try:
            await self._pick_up_abandoned(abandoned_after)
            await self._expire_paused()
        except SQLAlchemyError as e:
            log.warning("sweep failed: %s", e)

    async def _pick_up_abandoned(self, abandoned_after: float) -> None:
        async with self.c.db.session() as s:
            sweep = RunSweep(s)
            taken = [r for r in await sweep.abandoned(time.time() - abandoned_after) if await sweep.take(r)]
        for row in taken:
            principal = (row.snapshot or {}).get("principal") or {"user_id": row.user_id}
            log.warning("run %s lost its worker while %s: picking it up", row.id, row.status)
            await self.c.queue.enqueue({"type": "recover", "key": row.id, "job_id": f"{row.id}:recover:{uuid.uuid4().hex[:6]}",
                                        "run_id": row.id, "principal": principal})

    async def _expire_paused(self) -> None:
        now = time.time()
        async with self.c.db.session() as s:
            sweep = RunSweep(s)
            for row in await sweep.paused():
                snap = dict(row.snapshot or {})
                pending = snap.get("pending") or {}
                if now - row.updated_at < self._pause_limit(pending.get("kind", "")) or not await sweep.take(row, "expired"):
                    continue
                kept = [e for e in snap.get("journal", []) if e.get("status") in ("done", "irreversible")]
                snap.update(status="expired", pending=None,
                            reply="This waited too long for an answer, so I stopped." +
                                  (" What it already changed is still in place, and you can undo it." if kept else ""))
                await RunRepo(s, row.user_id).save(row.id, "expired", snap)
                self.c.changes.notify(row.id)

    async def _recover(self, s: AsyncSession, principal: Principal, run_id: str) -> None:
        uid = principal.user_id
        row = await RunRepo(s, uid).get(run_id)
        snap = dict(row.snapshot or {})
        tries = snap.get("recoveries", 0)
        if tries >= MAX_RECOVERIES:
            snap.update(status="failed", reply="This run kept stopping unexpectedly, so I gave up on it.",
                        errors=["too many restarts"])
            await RunRepo(s, uid).save(run_id, "failed", snap)
        elif not snap.get("plan"):                 # nothing has run yet: plan it again
            await RunRepo(s, uid).save(run_id, "queued", {**snap, "recoveries": tries + 1})
            await s.commit()
            await self._start(s, principal, run_id)
        elif snap.get("pending"):                  # your answer never took effect: the question is still open
            await RunRepo(s, uid).save(run_id, "waiting", {**snap, "status": "waiting"})
        else:
            await self._resume(s, principal, run_id, "recover", {})

    async def _save(self, s: AsyncSession, run: Run, ctx: RunContext, cache: SessionToolCache,
                    extra: dict[str, Any]) -> None:
        uid = run.principal.user_id
        await RunRepo(s, uid).save(run.id, run.status, {**run.snapshot(), **extra})
        if run.status != "running" and run.reply:
            run.audit.append({"event": "reply", "status": run.status, "text": run.reply})
        await AuditTrail(s, uid).add(run.id, run.session_id, run.drain_audit())
        await SessionRepo(s, uid).save_cache(run.session_id or "default", cache.to_dict())
        await self.c.policies.flush(s, uid, ctx.policy)
        recovered: list[str] = []
        if isinstance(ctx.vault, UserVault):
            recovered = await self.c.connections.after_run(s, uid, ctx.vault)   # last use, rejected credentials
        await s.commit()
        self.c.changes.notify(run.id)
        pending = run.pending.payload if run.pending and run.pending.kind == "connect" else {}
        if recovered and set(pending.get("apps", [])) <= set(recovered):
            log.info("run %s: %s renewed silently, resuming", run.id, ", ".join(recovered))
            await self.command(run.principal, run.id, "answer", {"text": f"{', '.join(recovered)} renewed automatically"})

    async def resume_after_connect(self, user_id: str, auth_ref: str) -> list[str]:
        """A credential was just saved: resume every run of this user that was waiting for that app."""
        async with self.c.db.session() as s:
            rows = await RunRepo(s, user_id).waiting()
        resumed = []
        for row in rows:
            snap = row.snapshot or {}
            pending = snap.get("pending") or {}
            apps = (pending.get("payload") or {}).get("apps") or [(pending.get("payload") or {}).get("app")]
            if pending.get("kind") == "connect" and auth_ref in apps:
                principal = Principal(**snap["principal"])
                await self.command(principal, row.id, "answer", {"text": f"I connected {auth_ref}."})
                resumed.append(row.id)
        return resumed

    async def _index_mcp(self, s: AsyncSession, principal: Principal, server_id: str) -> None:
        c, uid = self.c, principal.user_id
        row = await McpServerRepo(s, uid).get(server_id)
        vault = await c.connections.vault(s, uid)
        headers = vault.auth_headers(uid, row.auth_ref) if row.auth_ref and vault.is_connected(uid, row.auth_ref) else {}
        models = await c.models.for_user(s, uid)
        try:
            await c.onboarding.index_mcp_server(s, uid, server_id, headers=headers, llm=models.llm,
                                                embedder=models.embedder)
        except Exception as e:  # status already recorded on the server row
            log.info("MCP server %s indexing ended with error: %s", server_id, e)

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
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import BadRequest, Conflict
from atlas.core.logging import get_logger
from atlas.domain.guardrails.input_guard import check_user_input
from atlas.domain.models import Principal
from atlas.domain.session_cache import SessionToolCache
from atlas.infra.adapters.base import UserVault
from atlas.infra.adapters.http import HttpAdapter
from atlas.infra.adapters.mcp import McpAdapter
from atlas.infra.adapters.native import NativeAdapter
from atlas.infra.db.repositories import AuditTrail, McpServerRepo, MemoryRepo, ResultRepo, RunRepo, RunSweep, SessionRepo
from atlas.infra.llm.base import LLMError
from atlas.services.conversation import recall
from atlas.services.elicit import answer_for
from atlas.services.executor import Run, RunContext
from atlas.services.mcp_auth import provider_ref
from atlas.services.models import UserModels
from atlas.services.onboarding import server_of
from atlas.services.planner import OutOfScope, PlanningError
from atlas.services.search.router import ToolRouter

if TYPE_CHECKING:
    import httpx

    from atlas.core.changes import Changes
    from atlas.core.config import Settings
    from atlas.core.security import Cipher
    from atlas.infra.adapters.mcp_local import LocalServers
    from atlas.infra.adapters.native import NativeRegistry
    from atlas.infra.db.session import Database
    from atlas.infra.queue.jobs import JobQueue
    from atlas.services.catalog import CatalogService
    from atlas.services.connections import ConnectionService
    from atlas.services.executor import Executor
    from atlas.services.models import ModelService
    from atlas.services.onboarding import OnboardingService
    from atlas.services.planner import Planner
    from atlas.services.policies import PolicyService
    from atlas.services.preferences import PreferenceService
    from atlas.services.search.tool_index import ToolIndex
    from atlas.services.storage import StorageService

log = get_logger("atlas.assistant")


class AssistantDeps(Protocol):
    """What the assistant uses, and nothing more. The container provides it (container.py); the assistant reads these
    when it uses them, not once at the start, because the queue and plugins' pinned tools are set up after it."""
    settings: Settings
    db: Database
    cipher: Cipher
    queue: JobQueue
    changes: Changes
    catalog: CatalogService
    index: ToolIndex
    policies: PolicyService
    preferences: PreferenceService
    storage: StorageService
    connections: ConnectionService
    onboarding: OnboardingService
    models: ModelService
    planner: Planner
    executor: Executor
    natives: NativeRegistry
    local_mcp: LocalServers
    http_client: httpx.AsyncClient | None
    pinned: list[str]

HEARTBEAT_S = 30
ABANDONED_S = 120              # a run with no heartbeat for this long has lost its worker
SWEEP_S = 60
MAX_RECOVERIES = 3             # a run that keeps taking its worker down stops being retried


class AssistantService:
    def __init__(self, c: AssistantDeps) -> None:
        self.c = c

    # ================================================================ context
    async def context(self, s: AsyncSession, principal: Principal, models: UserModels,
                      cache: SessionToolCache | None = None) -> RunContext:
        """Everything one run may use, for one person: their tools, rules, tool router, model, adapters (MCP, HTTP,
        native) and credentials."""
        uid = principal.user_id
        c = self.c
        tools = await c.catalog.toolset(s, uid)
        policy = await c.policies.engine_for(s, uid)
        router = ToolRouter(session=s, index=c.index, tools=tools, embedder=models.embedder, policy=policy,
                            principal=principal, version=await c.catalog.version(s))
        servers = [server_of(r, c.cipher) for r in await McpServerRepo(s, uid).list()]
        if models.llm is None:
            raise BadRequest("no LLM configured: add an LLM profile in settings")
        return RunContext(
            principal=principal, tools=tools, router=router, policy=policy, llm=models.llm,
            adapters={"native": NativeAdapter(c.natives),
                      "mcp": McpAdapter(servers, allow_private=bool(c.settings.allow_private_endpoints),
                                        local=c.local_mcp),
                      "http": HttpAdapter(c.http_client, allow_private=bool(c.settings.allow_private_endpoints))},
            vault=await c.connections.vault(s, uid),
            on_tool_result=cache.record if cache else None)

    # ================================================================ commands (API side)
    async def chat(self, principal: Principal, session_id: str, text: str, *, wait: bool = False) -> dict[str, Any]:
        """Take a message: check it, save it as a queued run (or a refused one), and queue the job that plans and runs it."""
        await self.c.storage.check_room()                  # full: no new work until there's room again
        verdict = check_user_input(text)
        run_id = uuid.uuid4().hex[:16]
        said = verdict.text or text
        async with self.c.db.session() as s:
            uid = principal.user_id
            await SessionRepo(s, uid).opened(session_id, said)                  # also the ownership check
            if await RunRepo(s, uid).busy(session_id):     # one thing at a time per chat; other chats are free
                raise Conflict("Atlas is still working on a request in this chat. Let it finish, stop it, or start a "
                               "new chat.")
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
        """Approve, answer, stop or undo a run. A live answer goes straight to a waiting tool; anything else is checked
        against what the run is waiting for, then queued."""
        if action == "answer":
            for value in [payload.get("text", ""), *(payload.get("fields") or {}).values()]:
                verdict = check_user_input(str(value))
                if not verdict.allowed:
                    raise BadRequest(verdict.reason or "answer refused")
            payload = {**payload, "text": check_user_input(str(payload.get("text", ""))).text}
        live = self.c.executor.live
        if action == "answer" and (q := live.question(run_id, principal.user_id)) is not None:
            # a tool is waiting on this answer right now: it goes straight back to the call, which carries on
            try:
                got = answer_for(q, payload.get("text", ""), payload.get("fields"), bool(payload.get("decline")))
            except ValueError as e:
                raise BadRequest(str(e)) from e
            if live.deliver(run_id, principal.user_id, got):
                return await self.view(principal, run_id)
        if action == "stop":                    # a stop while a tool waits: let the call go, then the run is stopped
            live.deliver(run_id, principal.user_id, {"stop": True})
        async with self.c.db.session() as s:
            row = await RunRepo(s, principal.user_id).get(run_id)
            pending = (row.snapshot or {}).get("pending") or {}
            if pending.get("kind") == "sign_in" and row.status == "waiting":
                await self._sign_in_command(s, row, action)
                await s.commit()
                return await self.view(principal, run_id)
            asked = (pending.get("payload") or {}).get("elicitation")
            if action == "answer" and asked and row.status == "waiting":
                try:                            # checked here, while the person can still be told what's wrong
                    answer_for(asked, payload.get("text", ""), payload.get("fields"), bool(payload.get("decline")))
                except ValueError as e:
                    raise BadRequest(str(e)) from e
            if action == "approve" and (row.status != "waiting" or pending.get("kind") != "approval"):
                raise Conflict("run is not waiting for approval")
            if action == "answer" and (row.status != "waiting" or pending.get("kind") not in ("question", "connect")):
                raise Conflict("run is not waiting for an answer")
            if action == "stop" and row.status != "waiting":
                raise Conflict("only a request that's waiting on you can be stopped")
            if action == "undo" and row.status not in ("done", "partial", "cancelled", "failed", "expired"):
                raise Conflict("only finished runs can be undone")
            if action != "undo":
                row.status = "running"                       # claim it so a double click can't enqueue twice
        await self.c.queue.enqueue({"type": action, "key": run_id, "job_id": f"{run_id}:{action}:{uuid.uuid4().hex[:6]}",
                                    "run_id": run_id, "principal": principal.model_dump(), "payload": payload},
                                   wait=wait)
        return await self.view(principal, run_id)

    async def view(self, principal: Principal, run_id: str) -> dict[str, Any]:
        """A run as the app shows it: status, plan and step states, what it's waiting for (and until when), reply, notes
        and timings."""
        async with self.c.db.session() as s:
            row = await RunRepo(s, principal.user_id).get(run_id)
        snap = row.snapshot or {}
        out: dict[str, Any] = {"run_id": row.id, "status": row.status, "request": row.request, "session_id": row.session_id}
        if snap.get("plan"):
            out["goal"] = snap["plan"]["goal"]
            if snap["plan"].get("discovery"):
                out["discovery"] = snap["plan"]["discovery"]
            if snap["plan"].get("unsupported"):
                out["unsupported"] = snap["plan"]["unsupported"]
            out["plan"] = [{"id": n["id"], "type": n["type"], "tool": n.get("tool"), "deps": n["deps"],
                            "state": snap.get("state", {}).get(n["id"])} for n in snap["plan"]["nodes"]]
        for key in ("tool_calls", "llm_calls", "notes", "reply", "loaded_tools", "errors", "undo_report",
                    "missing", "discovery", "flags", "timings"):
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
        """A run's event log, for its owner."""
        async with self.c.db.session() as s:
            return list(((await RunRepo(s, principal.user_id).get(run_id)).snapshot or {}).get("trace", []))

    # ================================================================ jobs (worker side)
    async def handle_job(self, job: dict[str, Any]) -> None:
        """Run one background job (start, resume, recover, read a server's tools…), with a heartbeat while it works, and
        tell the live view when it's done."""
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
                elif job["type"] == "enrich_mcp":
                    await self._enrich_mcp(s, principal, job["server_id"], job.get("names") or [])
                else:
                    await self._resume(s, principal, job["run_id"], job["type"], job.get("payload") or {})
            except Exception as e:  # never leave a run stuck in "running"
                if not isinstance(e, (BadRequest, LLMError)):
                    log.exception("job %s for run %s failed", job["type"], job.get("run_id"))
                if "run_id" in job:
                    await s.rollback()
                    row = await RunRepo(s, principal.user_id).get(job["run_id"])
                    snap = dict(row.snapshot or {})
                    snap.update(reply="Something went wrong, so this stopped. Nothing after that point was done.",
                                errors=[str(e)])
                    await RunRepo(s, principal.user_id).save(job["run_id"], "failed", snap)

    async def _start(self, s: AsyncSession, principal: Principal, run_id: str) -> None:
        c, uid = self.c, principal.user_id
        if not await RunRepo(s, uid).claim(run_id, "queued", "planning"):
            return                     # another job already has it
        await s.commit()
        row = await RunRepo(s, uid).get(run_id)
        c.changes.notify(run_id)
        named, unsigned = await self._unsigned_servers(s, uid, row.request)
        if named:                      # its tools can't be seen until then: sign in first, then plan
            await self._wait_for_sign_in(s, principal, row, named)
            return
        prefs = await c.preferences.get(s, uid)                    # this person's speed and cost settings
        cache = SessionToolCache.from_dict(await SessionRepo(s, uid).get_cache(row.session_id),
                                           pinned=list(c.pinned), budget=prefs.tool_budget)
        models = await c.models.for_user(s, uid)
        ctx = await self.context(s, principal, models, cache)
        cache.next_turn()
        recoveries = (row.snapshot or {}).get("recoveries", 0)
        recalled = await recall(s, uid, row.session_id, run_id, ctx.llm)
        query = f"{recalled.last_request} {row.request}".strip()                # "send that to them" names nothing
        t0 = time.perf_counter()
        fresh = [t.name for t in await ctx.router.search(query, k=prefs.tool_budget)]
        timings: dict[str, Any] = {"search_ms": round((time.perf_counter() - t0) * 1000), "llm": [], "tools": []}
        llm_log = getattr(ctx.llm, "timings", None)
        if isinstance(llm_log, list):
            llm_log.clear()                    # recall above may have called the model; count from planning on
        loaded = cache.assemble(fresh)
        used_apps = {t.app for t in (ctx.tools.get(n) for n in cache.usage) if t}
        memory = await MemoryRepo(s, uid).all()
        await s.commit()                                           # don't hold a write lock while models think
        llm_before = ctx.llm.calls
        t0 = time.perf_counter()
        try:
            plan = await c.planner.plan(ctx, row.request, memory, loaded=loaded, boost_apps=used_apps,
                                        history=recalled.prompt())
        except (OutOfScope, PlanningError) as e:
            timings.update(planning_ms=round((time.perf_counter() - t0) * 1000), llm=list(llm_log or []))
            if isinstance(e, OutOfScope):
                reply = e.reply()
                if unsigned:           # maybe one of these could: say so, rather than just "no tool can"
                    names = ", ".join(r.app for r in unsigned)
                    reply += (f"\n\nYou've added {names}, but {'they need' if len(unsigned) > 1 else 'it needs'} you to "
                              "sign in before I can see what it can do. Sign in from Tools → Servers, or mention it by "
                              "name and I'll ask you to.")
                await AuditTrail(s, uid).add(run_id, row.session_id, [{"event": "out_of_scope", "reply": reply}])
                await RunRepo(s, uid).save(run_id, "out_of_scope", {
                    "reply": reply, "loaded_tools": loaded, "discovery": e.discovery,
                    "llm_calls": ctx.llm.calls - llm_before, "timings": timings,
                    "missing": [{"need": g.need, "why": g.why, "closest": g.closest, "blocked": g.blocked}
                                for g in e.gaps]})
            else:
                await AuditTrail(s, uid).add(run_id, row.session_id, [{"event": "plan_refused", "errors": e.errors}])
                await RunRepo(s, uid).save(run_id, "failed", {"reply": "I couldn't make a safe plan for that.",
                                                             "errors": e.errors, "loaded_tools": loaded,
                                                             "timings": timings})
            return
        timings["planning_ms"] = round((time.perf_counter() - t0) * 1000)
        run = c.executor.start(principal, plan, row.session_id, memory, run_id=run_id)
        run.max_tokens = prefs.max_tokens
        run.notes += [f"Not done, no tool can do this yet: {u['need']}" for u in plan.unsupported]   # the answer says so
        run.timings = {**timings, "llm": list(llm_log or [])}
        if isinstance(llm_log, list):
            llm: Any = ctx.llm
            llm.timings = run.timings["llm"]                    # later calls land in the run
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

    # ================================================================ servers waiting for sign-in
    # A server like Notion's refuses even to list its tools until you sign in, so nothing can plan with it. A request
    # that names one waits for the sign-in instead of failing, and is planned once the server's tools have been read.
    @staticmethod
    async def _unsigned_servers(s: AsyncSession, user_id: str, request: str) -> tuple[list[Any], list[Any]]:
        """The person's servers still waiting for sign-in that the request names, and all of them."""
        unsigned = [r for r in await McpServerRepo(s, user_id).list() if r.status == "needs_sign_in"]
        said = request.lower().replace("_", " ")
        named = [r for r in unsigned if re.search(rf"\b{re.escape(r.app.lower().replace('_', ' '))}\b", said)]
        return named, unsigned

    async def _wait_for_sign_in(self, s: AsyncSession, principal: Principal, row: Any, servers: list[Any]) -> None:
        names = " and ".join(r.app for r in servers)
        payload = {"message": f"{names} {'need' if len(servers) > 1 else 'needs'} you to sign in before I can use "
                              f"{'them' if len(servers) > 1 else 'it'}. Sign in, and I'll carry on with this request.",
                   "servers": [{"id": r.id, "app": r.app} for r in servers],
                   "apps": [provider_ref(r.id) for r in servers]}
        snap = {"principal": principal.model_dump(), "recoveries": (row.snapshot or {}).get("recoveries", 0),
                "status": "waiting", "pending": {"kind": "sign_in", "node": "", "payload": payload}}
        await RunRepo(s, principal.user_id).save(row.id, "waiting", snap)
        await AuditTrail(s, principal.user_id).add(row.id, row.session_id, [
            {"event": "waiting_for_sign_in", "servers": [r.app for r in servers]}])
        await s.commit()

    async def _plan_again(self, s: AsyncSession, row: Any) -> bool:
        """A run waiting for sign-in, planned now if every server it waits for has its tools. False if one doesn't."""
        uid = row.user_id
        ids = [x["id"] for x in (row.snapshot or {}).get("pending", {}).get("payload", {}).get("servers", [])]
        ready = {r.id for r in await McpServerRepo(s, uid).list() if r.status == "ready"}
        if not set(ids) <= ready or not await RunRepo(s, uid).claim(row.id, "waiting", "queued"):
            return False
        snap = row.snapshot or {}
        await RunRepo(s, uid).save(row.id, "queued", {"principal": snap.get("principal"),
                                                      "recoveries": snap.get("recoveries", 0)})
        await s.commit()
        await self.c.queue.enqueue({"type": "start", "key": row.id, "job_id": f"{row.id}:start:{uuid.uuid4().hex[:6]}",
                                    "run_id": row.id, "principal": snap.get("principal") or {"user_id": uid}})
        return True

    async def _after_tools_read(self, user_id: str, server_id: str) -> None:
        async with self.c.db.session() as s:
            for row in await RunRepo(s, user_id).waiting():
                pending = (row.snapshot or {}).get("pending") or {}
                waits_for = [x["id"] for x in (pending.get("payload") or {}).get("servers", [])]
                if pending.get("kind") == "sign_in" and server_id in waits_for and await self._plan_again(s, row):
                    log.info("run %s: %s is signed in, planning it now", row.id, server_id)
                    self.c.changes.notify(row.id)

    async def _signed_in(self, user_id: str, run_id: str, auth_ref: str) -> None:
        """The sign-in for a server this request waits for just arrived: the chat says so straight away."""
        async with self.c.db.session() as s:
            row = await RunRepo(s, user_id).get(run_id)
            snap = dict(row.snapshot or {})
            payload = dict(snap["pending"]["payload"])
            done = set(payload.get("signed_in") or []) | {auth_ref}
            left = [x["app"] for x in payload["servers"] if provider_ref(x["id"]) not in done]
            names = [x["app"] for x in payload["servers"] if provider_ref(x["id"]) in done]
            payload["signed_in"] = sorted(done)
            payload["message"] = (f"Signed in to {' and '.join(names)} ✓. Reading {'their' if len(names) > 1 else 'its'} "
                                  "tools, then I'll carry on with your request." if not left else
                                  f"Signed in to {' and '.join(names)} ✓. Now sign in to {' and '.join(left)}.")
            snap["pending"] = {**snap["pending"], "payload": payload}
            await RunRepo(s, user_id).save(run_id, "waiting", snap)
            await AuditTrail(s, user_id).add(run_id, row.session_id, [{"event": "signed_in", "auth_ref": auth_ref}])
        self.c.changes.notify(run_id)

    async def _sign_in_command(self, s: AsyncSession, row: Any, action: str) -> None:
        """Stop, or "I've signed in", on a run waiting for sign-in. It has no plan yet, so the executor isn't involved."""
        servers = row.snapshot["pending"]["payload"]["servers"]
        if action == "stop":
            snap = {**row.snapshot, "status": "cancelled", "pending": None, "reply": "Stopped. Nothing was done."}
            await RunRepo(s, row.user_id).save(row.id, "cancelled", snap)
        elif action == "answer":
            if not await self._plan_again(s, row):
                raise BadRequest(f"{' and '.join(x['app'] for x in servers)} isn't signed in yet: press Sign in first")
        else:
            raise Conflict("this request is waiting for you to sign in")
        self.c.changes.notify(row.id)

    async def _resume(self, s: AsyncSession, principal: Principal, run_id: str, action: str,
                      payload: dict[str, Any]) -> None:
        c, uid = self.c, principal.user_id
        row = await RunRepo(s, uid).get(run_id)
        run = Run.restore(await _loaded(s, run_id, row.snapshot))
        cache = SessionToolCache.from_dict(await SessionRepo(s, uid).get_cache(row.session_id), pinned=list(c.pinned),
                                           budget=(await c.preferences.get(s, uid)).tool_budget)
        ctx = await self.context(s, principal, await c.models.for_user(s, uid), cache)
        llm: Any = ctx.llm
        if isinstance(getattr(llm, "timings", None), list):
            llm.timings = run.timings.setdefault("llm", [])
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
            await c.executor.answer(run, ctx, str(payload.get("text", "")), payload.get("fields"),
                                    bool(payload.get("decline")))
        elif action == "stop":
            await c.executor.stop(run, ctx)
        elif action == "undo":
            extra["undo_report"] = await c.executor.undo(run, ctx)
        await self._save(s, run, ctx, cache, extra=extra)

    def _checkpointer(self, extra: dict[str, Any]) -> Callable[[Run], Awaitable[None]]:
        """Saves a run mid-flight, in its own session: parallel steps can ask at once, and the job's session is theirs."""
        lock = asyncio.Lock()

        async def save(run: Run) -> None:
            async with lock, self.c.db.session() as s:
                await RunRepo(s, run.principal.user_id).save(run.id, run.status,
                                                             await _stored(s, run.id, {**run.snapshot(), **extra}))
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
        """One pass of the sweeper: pick up runs whose worker died, and expire pauses nobody answered."""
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
        await RunRepo(s, uid).save(run.id, run.status, await _stored(s, run.id, {**run.snapshot(), **extra}))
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
            if pending.get("kind") == "sign_in" and auth_ref in apps:
                await self._signed_in(user_id, row.id, auth_ref)  # planned once its tools are read (_after_tools_read)
                resumed.append(row.id)
            elif pending.get("kind") == "connect" and auth_ref in apps:
                principal = Principal(**snap["principal"])
                await self.command(principal, row.id, "answer", {"text": f"I connected {auth_ref}."})
                resumed.append(row.id)
        return resumed

    async def reindex_after_connect(self, user_id: str, auth_ref: str) -> list[str]:
        """A credential was just saved: MCP servers that use it are read again (one that asked for sign-in gets its
        tools now)."""
        async with self.c.db.session() as s:
            ids = [r.id for r in await McpServerRepo(s, user_id).list() if r.auth_ref == auth_ref]
        for sid in ids:
            await self.c.queue.enqueue({"type": "index_mcp", "key": f"mcp:{sid}", "server_id": sid,
                                        "principal": Principal(user_id=user_id).model_dump()})
        return ids

    async def _index_mcp(self, s: AsyncSession, principal: Principal, server_id: str) -> None:
        c, uid = self.c, principal.user_id
        row = await McpServerRepo(s, uid).get(server_id)
        vault = await c.connections.vault(s, uid)
        headers = vault.auth_headers(uid, row.auth_ref) if row.auth_ref and vault.is_connected(uid, row.auth_ref) else {}
        models = await c.models.for_user(s, uid)
        mode = (await c.preferences.get(s, uid)).enrich
        try:
            report = await c.onboarding.index_mcp_server(s, uid, server_id, headers=headers, llm=models.llm,
                                                         embedder=models.embedder, enrich_mode=mode)
        except Exception as e:  # status already recorded on the server row
            log.info("MCP server %s indexing ended with error: %s", server_id, e)
            return
        await s.commit()
        await self._after_tools_read(uid, server_id)          # requests that waited for its sign-in go ahead
        if report.get("enrich_later"):                         # better descriptions, now that the tools work
            await c.queue.enqueue({"type": "enrich_mcp", "key": f"enrich:{server_id}", "server_id": server_id,
                                   "names": report["enrich_later"], "principal": principal.model_dump()})

    async def _enrich_mcp(self, s: AsyncSession, principal: Principal, server_id: str, names: list[str]) -> None:
        models = await self.c.models.for_user(s, principal.user_id)
        await s.commit()
        done = await self.c.onboarding.enrich_later(self.c.db, principal.user_id, server_id, names, llm=models.llm,
                                                    embedder=models.embedder)
        log.info("MCP server %s: better descriptions for %d of %d tools", server_id, done, len(names))


STORED_ABOVE = 32_000          # characters of JSON: a result bigger than this is kept out of the run's snapshot


async def _stored(s: AsyncSession, run_id: str, snap: dict[str, Any]) -> dict[str, Any]:
    """The snapshot with each large result replaced by a reference to its row. A run is saved many times while it
    works; a big file read would otherwise be rewritten (and re-encrypted) at every save. Unchanged results aren't
    written again."""
    out = dict(snap)
    for section in ("outputs", "partial"):
        values = dict(out.get(section) or {})
        for key, value in values.items():
            text = json.dumps(value, default=str)
            if len(text) > STORED_ABOVE:
                await ResultRepo(s).put(run_id, f"{section}.{key}", value, hashlib.sha256(text.encode()).hexdigest()[:32])
                values[key] = {"$stored": f"{section}.{key}"}
        out[section] = values
    return out


async def _loaded(s: AsyncSession, run_id: str, snap: dict[str, Any]) -> dict[str, Any]:
    marked = any(isinstance(v, dict) and "$stored" in v for sec in ("outputs", "partial")
                 for v in (snap.get(sec) or {}).values())
    if not marked:
        return snap
    stored = await ResultRepo(s).all(run_id)
    out = dict(snap)
    for section in ("outputs", "partial"):
        out[section] = {k: stored.get(v["$stored"]) if isinstance(v, dict) and "$stored" in v else v
                        for k, v in (snap.get(section) or {}).items()}
    return out

"""Use cases: chat, approve, answer, undo. Each one runs as a background job:

    chat -> (guard input) -> run row "queued" -> job: build user context -> session cache
         -> plan -> execute -> save snapshot (waiting | done | failed)

A user context contains only that user's tools, policies, credentials, MCP servers and
models; the executor never sees anything else.
"""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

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
from atlas.infra.db.repositories import McpServerRepo, MemoryRepo, RunRepo, SessionRepo
from atlas.infra.llm.base import LLMError
from atlas.services.executor import Run, RunContext
from atlas.services.models import UserModels
from atlas.services.planner import OutOfScope, PlanningError
from atlas.services.search.router import ToolRouter

if TYPE_CHECKING:
    from atlas.container import Container

log = get_logger("atlas.assistant")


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
        if not verdict.allowed:
            return {"status": "refused", "reply": verdict.reason or "I can't help with that.", "flags": verdict.flags}
        run_id = uuid.uuid4().hex[:16]
        async with self.c.db.session() as s:
            await SessionRepo(s, principal.user_id).get_cache(session_id)       # ownership check
            await RunRepo(s, principal.user_id).create(run_id, session_id, verdict.text)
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
            if action == "undo" and row.status not in ("done", "cancelled", "failed"):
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
        out: dict[str, Any] = {"run_id": row.id, "status": row.status, "request": row.request}
        if snap.get("plan"):
            out["goal"] = snap["plan"]["goal"]
            if snap["plan"].get("discovery"):
                out["discovery"] = snap["plan"]["discovery"]
            out["plan"] = [{"id": n["id"], "type": n["type"], "tool": n.get("tool"), "deps": n["deps"],
                            "state": snap.get("state", {}).get(n["id"])} for n in snap["plan"]["nodes"]]
        for key in ("tool_calls", "llm_calls", "notes", "reply", "loaded_tools", "errors", "undo_report",
                    "missing", "discovery"):
            if snap.get(key):
                out[key] = snap[key]
        if snap.get("pending"):
            p = snap["pending"]
            out["pending"] = {"kind": p["kind"], "node": p["node"], **p["payload"]}
        return out

    async def trace(self, principal: Principal, run_id: str) -> list[dict[str, Any]]:
        async with self.c.db.session() as s:
            return list(((await RunRepo(s, principal.user_id).get(run_id)).snapshot or {}).get("trace", []))

    # ================================================================ jobs (worker side)
    async def handle_job(self, job: dict[str, Any]) -> None:
        try:
            await self._handle_job(job)
        finally:                       # failed, refused, out of scope: the live view hears about it too
            if "run_id" in job:
                self.c.changes.notify(job["run_id"])

    async def _handle_job(self, job: dict[str, Any]) -> None:
        principal = Principal(**job["principal"])
        async with self.c.db.session() as s:
            try:
                if job["type"] == "start":
                    await self._start(s, principal, job["run_id"])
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
        row = await RunRepo(s, uid).get(run_id)
        await RunRepo(s, uid).save(run_id, "planning", {})
        await s.commit()
        c.changes.notify(run_id)
        cache = SessionToolCache.from_dict(await SessionRepo(s, uid).get_cache(row.session_id),
                                           pinned=list(c.pinned), budget=c.settings.tool_budget)
        models = await c.models.for_user(s, uid)
        ctx = await self.context(s, principal, models, cache)
        cache.next_turn()
        fresh = [t.name for t in await ctx.router.search(row.request, k=c.settings.tool_budget)]
        loaded = cache.assemble(fresh)
        used_apps = {t.app for t in (ctx.tools.get(n) for n in cache.usage) if t}
        memory = await MemoryRepo(s, uid).all()
        await s.commit()                                           # don't hold a write lock while models think
        llm_before = ctx.llm.calls
        try:
            plan = await c.planner.plan(ctx, row.request, memory, loaded=loaded, boost_apps=used_apps)
        except OutOfScope as e:
            await RunRepo(s, uid).save(run_id, "out_of_scope", {
                "reply": e.reply(), "loaded_tools": loaded, "discovery": e.discovery,
                "llm_calls": ctx.llm.calls - llm_before,
                "missing": [{"need": g.need, "why": g.why, "closest": g.closest, "blocked": g.blocked} for g in e.gaps]})
            return
        except PlanningError as e:
            await RunRepo(s, uid).save(run_id, "failed", {"reply": "I couldn't make a safe plan for that.",
                                                         "errors": e.errors, "loaded_tools": loaded})
            return
        run = c.executor.start(principal, plan, row.session_id, memory, run_id=run_id)
        run.llm_calls = ctx.llm.calls - llm_before
        if plan.discovery:
            run.event("discovery", gaps=plan.discovery.get("gaps", []), added=plan.discovery.get("added", []))
            loaded = loaded + [t for t in plan.discovery.get("added", []) if t not in loaded]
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
        if action == "approve":
            await c.executor.approve(run, ctx, reject_branches=payload.get("reject_branches") or [],
                                     cancel=bool(payload.get("cancel")), grant=payload.get("grant"))
        elif action == "answer":
            await c.executor.answer(run, ctx, str(payload.get("text", "")))
        elif action == "undo":
            extra["undo_report"] = await c.executor.undo(run, ctx)
        await self._save(s, run, ctx, cache, extra=extra)

    async def _save(self, s: AsyncSession, run: Run, ctx: RunContext, cache: SessionToolCache,
                    extra: dict[str, Any]) -> None:
        uid = run.principal.user_id
        await RunRepo(s, uid).save(run.id, run.status, {**run.snapshot(), **extra})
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

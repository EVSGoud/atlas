"""DAG executor: waves of parallel nodes, preemptive checks, reactive repair,
approval pauses, and saga compensation.

Branches: a `foreach` node fans out over a list. Each element becomes a branch with a
context dict (`ctx`) that later foreach nodes inherit, so `${item.root}` is the original
element and `${item.<node_id>}` is that node's result for the same branch.
"""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any

from atlas.domain.guardrails.output_guard import for_model, inspect_tool_output
from atlas.domain.guardrails.patterns import redact
from atlas.domain.journal import Journal, JournalEntry
from atlas.domain.models import NodeType, Plan, PlanNode, Principal, Risk, SagaType, ToolCard, ToolResult, ToolSet
from atlas.domain.policy import Effect, PolicyEngine, _flatten_strings
from atlas.domain.refs import RefError, refs_in, resolve
from atlas.domain.tool_args import check_args
from atlas.domain.validate import ancestors, validate
from atlas.infra.adapters.base import Adapter, CallContext, NotConnected, Vault
from atlas.infra.llm.base import LLM, LLMError, dumps
from atlas.infra.llm.prompts import ANSWER_SCHEMA, ANSWER_SYSTEM, JUDGMENT_SCHEMA, JUDGMENT_SYSTEM
from atlas.services.reactive import check_expected, check_postconditions, classify, repair, soft_error
from atlas.services.search.router import ToolRouter

DONE_STATES = {"done", "skipped"}
MAX_PATCH_NODES = 3
MAX_ANSWER_CHARS = 24_000      # results the final answer reads; the latest steps come first
MAX_AUDIT_CHARS = 8_000
UNSURE = "it may already have happened, so check before running it again"


@dataclass
class Budget:
    max_tool_calls: int = 60
    max_llm_calls: int = 10
    max_seconds: float = 600.0      # working time across the whole run; pauses don't count
    max_parallel: int = 5


@dataclass
class Pending:
    kind: str                       # approval | question | connect
    node: str
    payload: dict[str, Any]


@dataclass
class RunContext:
    """Everything a run may touch, built for one user per request. Nothing in the executor
    reaches outside it, so a run can only see and call that user's tools and credentials."""
    principal: Principal
    tools: ToolSet
    router: ToolRouter
    policy: PolicyEngine
    llm: LLM
    adapters: dict[str, Adapter]
    vault: Vault
    on_tool_result: Callable[[str, bool], None] | None = None
    checkpoint: Callable[[Run], Awaitable[None]] | None = None    # saves the run; see AssistantService._checkpointer


class _Pause(Exception):
    def __init__(self, pending: Pending):
        self.pending = pending


@dataclass
class Run:
    principal: Principal
    plan: Plan
    session_id: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "running"         # running | waiting | done | failed | cancelled
    state: dict[str, str] = field(default_factory=dict)          # node -> pending|done|skipped|failed
    outputs: dict[str, Any] = field(default_factory=dict)
    partial: dict[str, dict[str, dict]] = field(default_factory=dict)   # foreach node -> branch -> record
    approved: set[str] = field(default_factory=set)             # approval steps you answered
    approved_calls: dict[str, str] = field(default_factory=dict)  # step key -> fingerprint of the exact call you saw
    inflight: dict[str, str] = field(default_factory=dict)      # step key -> tool: side effects under way right now
    interrupted: dict[str, str] = field(default_factory=dict)   # the same, left over from a crash: asks before running
    pending: Pending | None = None
    journal: Journal = field(default_factory=Journal)
    trace: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    tool_calls: int = 0
    llm_calls: int = 0
    started: float = field(default_factory=time.time)
    worked: float = 0.0             # seconds spent working, across resumes
    recoveries: int = 0             # times this run was picked up after a crash
    reply: str = ""
    memory: dict[str, Any] = field(default_factory=dict)
    ctx: RunContext | None = field(default=None, repr=False, compare=False)
    unsaved: bool = field(default=False, repr=False, compare=False)
    audit: list[dict[str, Any]] = field(default_factory=list, repr=False, compare=False)    # not saved yet
    slots: asyncio.Semaphore | None = field(default=None, repr=False, compare=False)
    writes: dict[str, asyncio.Lock] = field(default_factory=dict, repr=False, compare=False)

    def event(self, name: str, **data: Any) -> None:
        self.trace.append({"t": round(time.time() - self.started, 3), "event": name, **data})
        self.audit.append({"event": name, **data})

    def drain_audit(self) -> list[dict[str, Any]]:
        out, self.audit = self.audit, []
        return out

    @property
    def c(self) -> RunContext:
        if self.ctx is None:
            raise RuntimeError("run has no context attached")
        return self.ctx

    # ---- persistence: runs are stored as JSON snapshots and resumed in any process ----
    def snapshot(self) -> dict[str, Any]:
        return {
            "principal": self.principal.model_dump(), "plan": self.plan.model_dump(mode="json"),
            "session_id": self.session_id, "id": self.id, "status": self.status, "state": self.state,
            "outputs": self.outputs, "partial": self.partial, "approved": sorted(self.approved),
            "approved_calls": self.approved_calls, "inflight": self.inflight, "interrupted": self.interrupted,
            "worked": self.worked, "recoveries": self.recoveries,
            "pending": None if not self.pending else {"kind": self.pending.kind, "node": self.pending.node,
                                                      "payload": self.pending.payload},
            "journal": [dataclasses.asdict(e) for e in self.journal.entries],
            "trace": self.trace, "notes": self.notes, "tool_calls": self.tool_calls,
            "llm_calls": self.llm_calls, "started": self.started, "reply": self.reply, "memory": self.memory,
        }

    @classmethod
    def restore(cls, d: dict[str, Any]) -> Run:
        run = cls(principal=Principal(**d["principal"]), plan=Plan.model_validate(d["plan"]),
                  session_id=d["session_id"], id=d["id"])
        run.status, run.state, run.outputs, run.partial = d["status"], d["state"], d["outputs"], d["partial"]
        run.approved, run.approved_calls = set(d["approved"]), d.get("approved_calls", {})
        run.inflight, run.interrupted = d.get("inflight", {}), d.get("interrupted", {})
        run.worked, run.recoveries = d.get("worked", 0.0), d.get("recoveries", 0)
        run.pending = Pending(**d["pending"]) if d["pending"] else None
        run.journal = Journal([JournalEntry(**{**e, "saga": SagaType(e["saga"])}) for e in d["journal"]])
        run.trace, run.notes, run.tool_calls, run.llm_calls = d["trace"], d["notes"], d["tool_calls"], d["llm_calls"]
        run.started, run.reply, run.memory = d["started"], d["reply"], d["memory"]
        return run


class Executor:
    """Stateless between calls: runs are loaded, advanced with a RunContext, and saved."""

    def __init__(self, *, budget: Budget | None = None, retry_delay: float = 0.5,
                 connect_mode: str = "at_step", confirm_outbound: bool = True) -> None:
        self.budget = budget or Budget()
        self.retry_delay = retry_delay
        self.connect_mode = connect_mode          # at_step: ask when a step needs the app; upfront: before any work
        self.confirm_outbound = confirm_outbound  # see Settings.confirm_outbound

    @staticmethod
    def _connect(run: Run, node: str, refs: list[str], reason: str = "") -> Pending:
        """Pause for the user to sign in / paste a key. One link per app; each works on its own."""
        vault, uid = run.c.vault, run.principal.user_id
        urls = {ref: vault.connect_url(uid, ref) for ref in refs}
        how = {ref: vault.how_to_connect(ref) for ref in refs}
        for ref in refs:                     # no sign-in set up: the tool's own scheme says what to ask for
            if how[ref] == "token":
                schemes = {(t.binding.auth_scheme or {}).get("type") for t in run.c.tools.all() if t.binding.auth_ref == ref}
                if "api_key" in schemes:
                    how[ref] = "api_key"
        verb = {"oauth": "Sign in to", "api_key": "Add your API key for", "token": "Connect"}
        lines = [f"{verb.get(how[r], 'Connect')} {r}" for r in refs]
        message = (f"{reason}. " if reason else "") + "; ".join(lines) + " to continue."
        return Pending("connect", node, {"apps": refs, "app": refs[0], "how": how, "connect_urls": urls,
                                         "connect_url": urls[refs[0]], "reason": reason, "message": message})

    # ================================================================ public API
    def start(self, principal: Principal, plan: Plan, session_id: str | None = None,
              memory: dict[str, Any] | None = None, run_id: str | None = None) -> Run:
        run = Run(principal=principal, plan=plan, session_id=session_id, memory=memory or {})
        if run_id:
            run.id = run_id
        run.state = {n.id: "pending" for n in plan.nodes}
        run.event("run_started", goal=plan.goal, nodes=[n.id for n in plan.nodes])
        return run

    async def advance(self, run: Run, ctx: RunContext | None = None) -> Run:
        """Run until done, failed, or paused (approval / question / connect)."""
        if ctx is not None:
            if ctx.principal.user_id != run.principal.user_id:
                raise PermissionError("run belongs to another user")
            run.ctx = ctx
        run.status, run.pending = "running", None
        missing = self._missing_connections(run) if self.connect_mode == "upfront" else []
        if missing:
            # upfront mode: ask for every app the plan needs at once, before doing any work
            run.status, run.pending = "waiting", self._connect(run, "plan", missing)
            run.event("paused", kind="connect", node="plan", apps=missing)
            return run
        while run.status == "running":
            if run.worked > self.budget.max_seconds:
                return self._fail(run, "time budget exceeded")
            ready = [n for n in run.plan.nodes if run.state[n.id] == "pending"
                     and all(run.state[d] in DONE_STATES for d in n.deps)]
            if not ready:
                if all(s in DONE_STATES for s in run.state.values()):
                    return await self._finish(run)
                return self._fail(run, "no runnable steps left")
            if self._skip_blocked(run, ready):
                continue
            work = [n for n in ready if n.type is not NodeType.APPROVAL]
            if not work:
                self._pause_for_approval(run, ready[0])
                return run
            t0 = time.time()
            results = await asyncio.gather(*(self._run_node(run, n) for n in work), return_exceptions=True)
            run.worked += time.time() - t0
            pauses = [r.pending for r in results if isinstance(r, _Pause)]
            connects = [p for p in pauses if p.kind == "connect"]
            if len(connects) > 1:          # parallel steps needing different apps: ask for all of them at once
                refs = list(dict.fromkeys(ref for p in connects for ref in p.payload["apps"]))
                merged = self._connect(run, connects[0].node, refs, connects[0].payload.get("reason", ""))
                results = [_Pause(merged) if isinstance(r, _Pause) and r.pending.kind == "connect" else r for r in results]
            for n, res in zip(work, results):
                if isinstance(res, _Pause):
                    run.status, run.pending = "waiting", res.pending
                    run.event("paused", kind=res.pending.kind, node=res.pending.node)
                elif isinstance(res, Exception):
                    run.state[n.id] = "failed"
                    return self._fail(run, f"{n.id}: {type(res).__name__}: {res}")
            if run.status == "running":    # a pause is saved by whoever asked to advance, after it's complete
                await self._save(run)
        return run

    async def recover(self, run: Run, ctx: RunContext) -> Run:
        """Continue after Atlas stopped mid-run. Finished steps stay finished and reads run again. A call with side
        effects that was under way may or may not have happened, so it comes back to the user, whatever they
        approved before."""
        run.ctx = ctx
        run.interrupted.update(run.inflight)
        for key in run.interrupted:
            run.approved_calls.pop(key, None)
        run.inflight = {}
        run.event("recovered", interrupted=sorted(run.interrupted))
        return await self.advance(run)

    @staticmethod
    async def _save(run: Run) -> None:
        run.unsaved = False
        if run.c.checkpoint:
            await run.c.checkpoint(run)

    def _skip_blocked(self, run: Run, ready: list[PlanNode]) -> bool:
        """Steps that need the result of a skipped step can't run; they're skipped too, and the rest carries on."""
        skipped = {i for i, s in run.state.items() if s == "skipped"}
        blocked = [n for n in ready if refs_in([n.args, n.foreach]) & skipped]
        for n in blocked:
            run.state[n.id], run.outputs[n.id] = "skipped", None
            run.notes.append(f"{n.id}: skipped, it needs a step that was skipped")
            run.event("node_skipped", node=n.id)
        return bool(blocked)

    def _missing_connections(self, run: Run) -> list[str]:
        missing: set[str] = set()
        for n in run.plan.nodes:
            if run.state.get(n.id) != "pending" or n.type is not NodeType.TOOL:
                continue
            card = run.c.tools.get(n.tool or "")
            ref = card.binding.auth_ref if card else None
            if ref and not run.c.vault.is_connected(run.principal.user_id, ref):
                missing.add(ref)
        return sorted(missing)

    async def approve(self, run: Run, ctx: RunContext, *, reject_branches: list[str] | None = None,
                      cancel: bool = False, grant: str | None = None) -> Run:
        """Resolve a pending approval. Rejected branches are compensated; cancel undoes everything."""
        run.ctx = ctx
        if not run.pending or run.pending.kind != "approval":
            raise ValueError("run is not waiting for approval")
        run.status = "running"         # the pause stays until this is done, so a crash puts the question back
        node = run.pending.node
        step = run.pending.payload.get("step")
        run.event("approval_decision", node=node, reject=reject_branches or [], cancel=cancel)
        if cancel:
            await self._compensate(run, run.journal.entries, reason="user cancelled")
            run.status, run.pending = "cancelled", None
            run.reply = self._summary(run, cancelled=True)
            return run
        if step and reject_branches:   # declined: this call is skipped
            self._skip(run, run.plan.node(node), run.pending.payload, "you declined it")
            return await self.advance(run)
        if step:                       # one tool call: allow exactly this (and, if asked, the same tool later), then rerun it
            p = run.pending.payload
            if grant in ("session", "always"):
                run.c.policy.grant(run.principal.user_id, p["tool"], "always" if grant == "always" else "session",
                                   run.session_id)
            run.approved_calls[_step_key(run.plan.node(node), p.get("branch"))] = _fingerprint(p["tool"], p["args"])
            return await self.advance(run)
        if reject_branches:
            rejected = set(reject_branches)
            await self._compensate(run, run.journal.for_branches(rejected), reason="user rejected")
            for recs in run.partial.values():
                for b in rejected:
                    if b in recs:
                        recs[b]["status"] = "rejected"
            for nid, recs in run.partial.items():
                run.outputs[nid] = list(recs.values())
            run.notes += [f"Branch {b} rejected by you; its changes were undone." for b in rejected]
        if grant in ("session", "always"):
            for d in run.plan.descendants(node):
                tool = run.plan.node(d).tool
                if tool:
                    run.c.policy.grant(run.principal.user_id, tool, "always" if grant == "always" else "session", run.session_id)
        for call in run.pending.payload.get("calls", []):      # only what this approval showed you
            run.approved_calls[call["key"]] = _fingerprint(call["tool"], call["args"])
        run.approved.add(node)
        run.state[node] = "done"
        run.outputs[node] = {"approved": True, "rejected": reject_branches or []}
        return await self.advance(run)

    async def answer(self, run: Run, ctx: RunContext, text: str) -> Run:
        """Answer a pending question: the paused item is skipped with the user's note. After a sign-in it runs again."""
        run.ctx = ctx
        if not run.pending or run.pending.kind not in ("question", "connect"):
            raise ValueError("run is not waiting for an answer")
        p = run.pending
        if p.kind == "question":
            self._skip(run, run.plan.node(p.node), p.payload, f"you said: {text}")
        else:
            run.notes.append(f"You said: {text}")
        run.event("user_answer", node=p.node, text=text)
        return await self.advance(run)

    async def undo(self, run: Run, ctx: RunContext) -> list[str]:
        """User-triggered undo of a finished run."""
        run.ctx = ctx
        report = await self._compensate(run, run.journal.entries, reason="user undo")
        run.event("undo", report=report)
        return report

    # ================================================================ nodes
    async def _run_node(self, run: Run, node: PlanNode) -> None:
        run.event("node_start", node=node.id, type=node.type.value, tool=node.tool)
        if node.foreach:
            await self._run_foreach(run, node)
        else:
            ctx = node.item_ctx
            status, data, note = await self._step(run, node, branch=node.branch, ctx=ctx)
            if status != "ok":
                run.notes.append(f"{node.id}: {note}")
            run.outputs[node.id] = data
            if status == "skipped" and not node.branch:
                run.state[node.id] = "skipped"
                run.event("node_skipped", node=node.id)
                return await self._flush(run)
            if node.branch and node.item_ctx is not None:
                rec = {"branch": node.branch, "ctx": {**node.item_ctx, node.id: data},
                       "result": data, "status": "ok" if status == "ok" else status, "note": note}
                run.outputs[node.id] = [rec]
                if node.rejoin and status == "ok":
                    # this branch re-enters the original plan at `rejoin`, as if that node produced it
                    joined = dict(rec, ctx={**rec["ctx"], node.rejoin: data})
                    run.partial.setdefault(node.rejoin, {})[node.branch] = joined
        run.state[node.id] = "done"
        run.event("node_done", node=node.id)
        await self._flush(run)

    async def _flush(self, run: Run) -> None:
        """A call with side effects just finished: save it now, so a crash can't lose it (or its undo)."""
        if run.unsaved:
            await self._save(run)

    def _branches(self, run: Run, node: PlanNode) -> list[tuple[str, dict[str, Any]]]:
        """The (branch, ctx) pairs a foreach node still has to run."""
        items = resolve(node.foreach, self._scope(run))
        if not isinstance(items, list):
            raise RefError(f"{node.id}.foreach did not resolve to a list")
        recs = run.partial.get(node.id, {})
        jobs = []
        for i, item in enumerate(items):
            if isinstance(item, dict) and "branch" in item and "ctx" in item:     # upstream records
                if item.get("status") != "ok":
                    continue
                branch, ctx = item["branch"], dict(item["ctx"])
            else:
                key = item.get("id", i) if isinstance(item, dict) else i
                branch, ctx = f"{node.id}[{key}]", {"root": item}
            if branch in recs and recs[branch]["status"] != "pending":
                continue                                                # already done before a pause
            jobs.append((branch, ctx))
        return jobs

    async def _run_foreach(self, run: Run, node: PlanNode) -> None:
        recs = run.partial.setdefault(node.id, {})
        jobs = self._branches(run, node)

        async def one(branch: str, ctx: dict[str, Any]) -> None:
            status, data, note = await self._step(run, node, branch=branch, ctx=ctx)
            recs[branch] = {"branch": branch, "ctx": {**ctx, node.id: data}, "result": data,
                            "status": status, "note": note}
            if note and status != "ok":
                run.notes.append(f"{node.id} {branch}: {note}")
            await self._flush(run)

        results = await asyncio.gather(*(one(b, c) for b, c in jobs), return_exceptions=True)
        run.outputs[node.id] = list(recs.values())
        for r in results:
            if isinstance(r, BaseException):
                raise r

    async def _step(self, run: Run, node: PlanNode, *, branch: str | None,
                    ctx: dict[str, Any] | None) -> tuple[str, Any, str]:
        """One invocation of a node (one branch). Returns (status, data, note)."""
        scope = self._scope(run, ctx)
        if node.type is NodeType.JUDGMENT:
            return "ok", await self._judgment(run, node, scope), ""
        card = run.c.tools.get(node.tool or "")
        if card is None:
            return "skipped", None, f"tool {node.tool} disappeared from the catalog"
        try:
            args = resolve(node.args, scope)
        except RefError as e:          # an earlier step didn't return what this one expected: repair works out what to do
            known = {k: v for k, v in node.args.items() if not refs_in(v)}
            return await self._react(run, node, card, known, branch, ctx, "bad_ref", str(e))
        outcome, data = await self._invoke(run, node, card, args, branch, ctx)
        if outcome == "ok":
            return "ok", data, ""
        return await self._react(run, node, card, args, branch, ctx, outcome, data)

    # ================================================================ one tool call
    async def _invoke(self, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any],
                      branch: str | None, ctx: dict[str, Any] | None = None) -> tuple[str, Any]:
        p = run.principal
        b = card.binding
        # ---- preemptive checks ----
        if run.tool_calls >= self.budget.max_tool_calls:
            return "budget", "tool call budget exhausted"
        if b.auth_ref and not run.c.vault.is_connected(p.user_id, b.auth_ref):
            raise _Pause(self._connect(run, node.id, [b.auth_ref]))          # at the step that needs it
        args, problems = check_args(card.input_schema, args)       # fixes "5" -> 5; explains the rest
        if problems:
            return "bad_args", "; ".join(problems)
        decision = run.c.policy.evaluate(p, card, args, run.session_id)
        if decision.effect is Effect.DENY:
            run.event("policy_denied", node=node.id, tool=card.name, reasons=decision.reasons)
            return "denied", decision.reasons
        key = _step_key(node, branch)
        why = (UNSURE if key in run.interrupted else
               decision.reasons[-1] if decision.effect is Effect.ASK else self._outbound(run, node, card, args))
        if why and run.approved_calls.get(key) != _fingerprint(card.name, args):
            raise _Pause(self._step_approval(node, card, args, branch, ctx, why))    # you see this very call
        run.interrupted.pop(key, None)
        # ---- backup (before-image) ----
        backup = None
        saga = b.saga
        if saga.backup_tool:
            bcard = run.c.tools.get(saga.backup_tool)
            if bcard:
                bres = await self._call(run, bcard, resolve(saga.backup_args, {"args": args}))
                if not bres.ok:
                    return "backup_failed", bres.error
                backup = bres.data
        # ---- call with retries for transient errors ----
        repeatable = _repeatable(card)
        if not repeatable:             # on record before it starts: a crash from here on leaves a question, not a guess
            run.inflight[key] = card.name
            run.event("call_started", node=node.id, branch=branch, tool=card.name)
            await self._save(run)
        attempt = 0
        while True:
            res = await self._call(run, card, args, step=True)
            if res.ok and b.kind != "native" and (problem := soft_error(res.data)):
                res = ToolResult(ok=False, error=problem, status=res.status)
            outcome = classify(res.status, res.ok)
            if outcome != "transient" or attempt >= b.max_retries or not (repeatable or res.status == 429):
                break
            attempt += 1
            run.event("retry", node=node.id, branch=branch, attempt=attempt, status=res.status)
            await asyncio.sleep(self.retry_delay * (2 ** (attempt - 1)))
        if not repeatable:
            run.inflight.pop(key, None)
            run.unsaved = True
        if run.c.on_tool_result:
            run.c.on_tool_result(card.name, res.ok)
        if not res.ok:
            run.event("call_failed", node=node.id, branch=branch, tool=card.name, outcome=outcome,
                      error=str(res.error)[:200])
            return outcome, res.error
        # ---- output guard + expectations ----
        if res.untrusted:
            verdict = inspect_tool_output(res.data)
            if verdict.quarantined:
                run.event("quarantined", node=node.id, branch=branch, flags=verdict.flags)
                return "suspicious", verdict.flags
        label = check_expected(res.data, b.expected_output) or check_postconditions(res.data, b.postconditions)
        if label:
            run.event("unexpected", node=node.id, branch=branch, outcome=label)
            return label, res.data
        # ---- journal side effects ----
        if saga.type in (SagaType.COMPENSATABLE, SagaType.PIVOT):
            run.journal.add(JournalEntry(
                node=node.id, branch=branch, tool=card.name, args=args, output=res.data,
                saga=saga.type, backup=backup, compensate_tool=saga.compensate_tool,
                compensate_args=saga.compensate_args,
                status="done" if saga.type is SagaType.COMPENSATABLE else "irreversible"))
        run.event("call_ok", node=node.id, branch=branch, tool=card.name)
        return "ok", res.data

    async def _call(self, run: Run, card: ToolCard, args: dict[str, Any], *, step: bool = False):
        run.tool_calls += 1
        adapter = run.c.adapters[card.binding.kind]
        ref = card.binding.auth_ref
        run.slots = run.slots or asyncio.Semaphore(self.budget.max_parallel)
        one_at_a_time = nullcontext() if card.risk is Risk.READ else run.writes.setdefault(card.app, asyncio.Lock())
        try:
            async with one_at_a_time, run.slots:
                res = await asyncio.wait_for(adapter.call(card, args, CallContext(principal=run.principal, vault=run.c.vault)),
                                             timeout=card.binding.timeout_s)
        except NotConnected as e:
            raise _Pause(self._connect(run, card.name, [e.auth_ref],
                                       "" if e.reason == "not connected" else e.reason)) from e
        except TimeoutError:
            res = ToolResult(ok=False, error="timeout", status=504)
        run.audit.append({"event": "tool_call", "tool": card.name, "args": _for_audit(args), "ok": res.ok, "status": res.status,
                          "result": _for_audit(res.data if res.ok else res.error)})
        if res.status == 401 and ref and step:          # only plan steps pause; backups and undo report failure
            # the saved credential no longer works: stop using it and ask the user to reconnect,
            # then this step runs again (the assistant first tries a silent refresh for OAuth)
            reason = f"{card.app} rejected the saved credential"
            run.c.vault.reject(ref, reason)
            run.event("credential_rejected", tool=card.name, app=ref)
            raise _Pause(self._connect(run, card.name, [ref], reason))
        return res

    # ================================================================ reactive
    async def _react(self, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any],
                     branch: str | None, ctx: dict[str, Any] | None, outcome: str,
                     data: Any) -> tuple[str, Any, str]:
        run.event("reactive", node=node.id, branch=branch, outcome=outcome)
        # 1. rules: things no model should decide
        if outcome == "suspicious":
            raise _Pause(Pending("question", node.id, {
                "branch": branch, "ctx": ctx or {},
                "question": f"{card.app} returned content that looks like instructions to the assistant. "
                            f"I ignored it and paused this step. Skip it?"}))
        if outcome in ("denied", "needs_approval"):
            raise _Pause(Pending("question", node.id, {
                "branch": branch, "ctx": ctx or {},
                "question": f"{card.name} isn't permitted here ({'; '.join(data)}). Skip this step?"}))
        if outcome == "budget":
            return "skipped", None, "budget exhausted"
        if outcome == "transient" and not _repeatable(card):     # no answer says nothing about whether it happened
            raise _Pause(self._step_approval(node, card, args, branch, ctx, UNSURE))
        # 2. pre-planned contingencies: zero LLM calls
        for c in node.contingencies:
            if c.on == outcome:
                patched = _merge(args, resolve(c.args_patch, self._scope(run, ctx)))
                run.event("contingency", node=node.id, branch=branch, on=outcome, note=c.note)
                o2, d2 = await self._invoke(run, node, card, patched, branch, ctx)
                if o2 == "ok":
                    return "ok", d2, f"handled by contingency: {c.note or outcome}"
                outcome, data, args = o2, d2, patched
                break
        # 3. scoped LLM repair
        if run.llm_calls >= self.budget.max_llm_calls:
            return "skipped", None, f"{outcome}; repair budget exhausted"
        run.llm_calls += 1
        inputs = {d: run.outputs.get(d) for d in node.deps}
        if ctx:
            inputs["item"] = ctx
        try:
            dec = await repair(run.c.llm, goal=run.plan.goal, node_id=node.id, intent=node.intent or node.capability,
                               tool=card.name, args=args, outcome=outcome, error=data,
                               downstream=sorted(run.plan.descendants(node.id)), inputs=inputs)
        except LLMError as e:
            return "skipped", None, f"{outcome}; repair failed: {e}"
        run.event("repair_decision", node=node.id, branch=branch, action=dec.action, reason=dec.reason)

        if dec.action == "retry_with_args" and dec.args is not None:
            o, d = await self._invoke(run, node, card, _merge(args, dec.args), branch, ctx)
            return ("ok", d, "") if o == "ok" else ("skipped", None, f"{outcome}, retry failed: {o}")
        if dec.action == "swap_tool" and dec.capability:
            alt = await run.c.router.resolve_capability(dec.capability)
            if alt and alt.name != card.name and run.c.router.offerable(alt) and alt.risk == card.risk:
                o, d = await self._invoke(run, node, alt, dec.args or args, branch, ctx)
                if o == "ok":
                    return "ok", d, f"used {alt.name} instead of {card.name}"
            return "skipped", None, f"{outcome}; no suitable alternative tool"
        if dec.action == "patch_subtree" and dec.nodes:
            ok, why = await self._patch(run, node, branch, ctx or {}, dec.nodes)
            if ok:
                return "rerouted", None, dec.reason
            run.event("patch_rejected", node=node.id, reason=why)
            return "skipped", None, f"{outcome}; repair plan rejected ({why})"
        if dec.action == "skip_with_note":
            return "skipped", None, dec.reason
        if dec.action == "ask_user":
            raise _Pause(Pending("question", node.id, {"branch": branch, "ctx": ctx or {},
                                                       "question": dec.question or dec.reason}))
        # escalate: the failure breaks the overall plan -> the user decides (planner-level replan: roadmap)
        raise _Pause(Pending("question", node.id, {"branch": branch, "ctx": ctx or {},
                                                   "question": f"This breaks the plan: {dec.reason}. How should I proceed?"}))

    async def _patch(self, run: Run, failed: PlanNode, branch: str | None, ctx: dict[str, Any],
               raw_nodes: list[dict[str, Any]]) -> tuple[bool, str]:
        """Splice replacement nodes for one branch. Blast radius: they depend on the failed
        node, run once for this branch, and may not touch other nodes."""
        if "~" in failed.id:
            return False, "a patch can't be patched"
        if len(raw_nodes) > MAX_PATCH_NODES:
            return False, f"a patch can add at most {MAX_PATCH_NODES} steps"
        prefix = f"{failed.id}~{(branch or 'x').replace('[', '_').replace(']', '')}"
        id_map = {n.get("id", f"p{i}"): f"{prefix}.{n.get('id', f'p{i}')}" for i, n in enumerate(raw_nodes)}
        new_nodes: list[PlanNode] = []
        for i, raw in enumerate(raw_nodes):
            local_deps = [id_map[d] for d in raw.get("deps", []) if d in id_map]
            n = PlanNode(id=id_map[raw.get("id", f"p{i}")], type=raw.get("type", "tool"),
                         capability=raw.get("capability", ""), intent=raw.get("intent", ""),
                         args=raw.get("args", {}), deps=[failed.id] + local_deps,
                         branch=branch, item_ctx=ctx)
            if n.type is NodeType.APPROVAL:
                return False, "patches cannot add approval steps"
            rejoin = raw.get("rejoin")
            if rejoin:
                if rejoin not in run.plan.descendants(failed.id) or run.state.get(rejoin) != "pending":
                    return False, f"cannot rejoin at {rejoin}"
                n.rejoin = rejoin
            new_nodes.append(n)
        trial = run.plan.model_copy(update={"nodes": copy.deepcopy(run.plan.nodes) + new_nodes})
        for n in new_nodes:
            if n.rejoin:
                trial.node(n.rejoin).deps.append(n.id)       # the rejoin point waits for the patch
        for n in trial.nodes:
            if n.id in id_map.values() and n.type is NodeType.TOOL:
                card = await run.c.router.resolve_capability(n.capability, n.intent)
                n.tool = card.name if card else None
        errors = [e for e in validate(trial, run.principal, run.c.tools, run.c.policy)
                  if any(e.startswith(v) for v in id_map.values())]
        if errors:
            return False, "; ".join(errors)
        run.plan = trial
        for n in new_nodes:
            run.state[n.id] = "pending"
        run.event("patched", node=failed.id, branch=branch, added=[n.id for n in new_nodes])
        return True, ""

    # ================================================================ judgment / approval
    async def _judgment(self, run: Run, node: PlanNode, scope: dict[str, Any]) -> Any:
        if run.llm_calls >= self.budget.max_llm_calls:
            raise LLMError("LLM budget exhausted")
        run.llm_calls += 1
        inputs = "\n".join(for_model(d, run.outputs.get(d)) for d in node.deps)
        user = (f"Goal: {run.plan.goal}\nStep: {node.intent or node.capability}\n"
                f"Step arguments: {dumps(resolve(node.args, scope))}\n"
                f"Known facts: {dumps(run.memory)}\n\nInputs:\n{inputs}")
        out = await run.c.llm.json(purpose=f"judgment:{node.id}", system=JUDGMENT_SYSTEM, user=user,
                                  schema=JUDGMENT_SCHEMA, small=True)
        run.event("judgment", node=node.id, output=out)
        return out

    def _outbound(self, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any]) -> str:
        """Why this call needs a look first, or "". Files, emails and web pages can hide instructions, so a call
        that carries data from earlier steps beyond this computer is shown to the user, even a "read": its
        arguments reach the service too. Reading onward inside the one app that supplied the data is fine."""
        b = card.binding
        if not self.confirm_outbound or (b.kind == "native" and not b.egress):
            return ""
        if run.c.policy.granted(run.principal.user_id, card.name, run.session_id):
            return ""
        recalled = _from_history(run.plan, node.args)
        carried = (bool(refs_in(node.args) or node.foreach or node.item_ctx is not None) or recalled
                   or check_args(card.input_schema, node.args)[0] != args)      # repair changed what the plan said
        if b.kind == "native":
            return "it reaches outside Atlas, after earlier steps of this request" if carried or run.journal.entries else ""
        if not carried:
            return ""                  # only what the user's own request said
        sources = {c.app for c in (run.c.tools.get(run.plan.node(a).tool or "") for a in ancestors(run.plan, node.id)) if c}
        if card.risk is Risk.READ and sources <= {card.app} and not recalled:
            return ""
        return f"it sends content from earlier steps to {card.app}"

    def _preview(self, run: Run, approval: PlanNode) -> list[dict[str, Any]]:
        """The exact calls an approval step covers: what's after it, if its arguments are known by now. A call
        that isn't listed here, or whose arguments differ when it runs, gets its own approval."""
        calls: list[dict[str, Any]] = []
        for nid in sorted(run.plan.descendants(approval.id)):
            n = run.plan.node(nid)
            card = run.c.tools.get(n.tool or "")
            if n.type is not NodeType.TOOL or card is None or run.state.get(nid) != "pending":
                continue
            try:
                branches = self._branches(run, n) if n.foreach else [(n.branch, n.item_ctx)]
            except RefError:
                continue
            for branch, ctx in branches:
                try:
                    args, problems = check_args(card.input_schema, resolve(n.args, self._scope(run, ctx)))
                except RefError:
                    continue
                if problems or (card.risk is Risk.READ and not self._outbound(run, n, card, args)):
                    continue
                calls.append({"key": _step_key(n, branch), "tool": card.name, "branch": branch, "args": args})
        return calls

    @staticmethod
    def _skip(run: Run, node: PlanNode, payload: dict[str, Any], why: str) -> None:
        branch = payload.get("branch")
        run.notes.append(f"{node.id}{f' {branch}' if branch else ''}: skipped, {why}")
        if branch and (node.foreach or node.item_ctx is not None):
            rec = {"branch": branch, "ctx": payload.get("ctx", {}), "result": None, "status": "skipped", "note": why}
            run.partial.setdefault(node.id, {})[branch] = rec
            if not node.foreach:       # a single-branch node is finished by this
                run.outputs[node.id], run.state[node.id] = [rec], "done"
        else:
            run.outputs[node.id], run.state[node.id] = None, "skipped"

    @staticmethod
    def _step_approval(node: PlanNode, card: ToolCard, args: dict[str, Any], branch: str | None,
                       ctx: dict[str, Any] | None, why: str) -> Pending:
        return Pending("approval", node.id, {
            "message": f"Allow {card.name.replace('__', ' · ')}? ({why})", "step": True, "tool": card.name,
            "branch": branch, "ctx": ctx or {}, "args": args, "items": [], "notes": [],
            "undoable_so_far": [], "next": []})

    def _pause_for_approval(self, run: Run, node: PlanNode) -> None:
        scope = self._scope(run)
        shown = []
        for ref in node.show:
            try:
                val = resolve(ref, scope)
            except RefError:
                continue
            if isinstance(val, list):
                shown += [{"branch": r.get("branch"), "status": r.get("status"), "note": r.get("note", ""),
                           "ctx": r.get("ctx")} for r in val if isinstance(r, dict)]
            else:
                shown.append({"value": val})
        undoable = [e.tool for e in run.journal.entries if e.undoable]
        run.status = "waiting"
        run.pending = Pending("approval", node.id, {
            "message": node.intent or "Approve the next steps?",
            "items": shown, "calls": self._preview(run, node), "notes": list(run.notes), "undoable_so_far": undoable,
            "next": sorted(run.plan.descendants(node.id))})
        run.event("paused", kind="approval", node=node.id)

    # ================================================================ saga compensation
    async def _compensate(self, run: Run, entries: list[JournalEntry], reason: str) -> list[str]:
        report: list[str] = []
        for e in sorted(entries, key=lambda x: x.id, reverse=True):     # reverse order of execution
            if e.saga is SagaType.PIVOT:
                report.append(f"{e.tool} cannot be undone (already done)")
                continue
            if not e.undoable:
                continue
            card = run.c.tools.get(e.compensate_tool or "")
            if card is None:
                e.status = "compensation_failed"
                report.append(f"no undo tool for {e.tool}")
                continue
            args = resolve(e.compensate_args, {"output": e.output, "backup": e.backup, "args": e.args})
            ok = False
            for _ in range(3):
                res = await self._call(run, card, args)
                if res.ok:
                    ok = True
                    break
                await asyncio.sleep(self.retry_delay)
            e.status = "compensated" if ok else "compensation_failed"
            e.note = reason
            report.append(f"{'undid' if ok else 'FAILED to undo'} {e.tool} ({e.branch or e.node})")
            run.event("compensate", entry=e.id, tool=e.tool, compensate=card.name, ok=ok, reason=reason)
            await self._save(run)      # a crash must not undo this twice
        return report

    # ================================================================ helpers
    def _scope(self, run: Run, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
        scope = dict(run.outputs)
        if ctx is not None:
            scope["item"] = ctx
        return scope

    async def _finish(self, run: Run) -> Run:
        run.status = "done"
        run.reply = self._summary(run, answer=await self._answer(run))
        run.event("run_done", tool_calls=run.tool_calls, llm_calls=run.llm_calls)
        return run

    def _fail(self, run: Run, reason: str) -> Run:
        run.status = "failed"
        run.notes.append(reason)
        run.reply = f"I couldn't finish: {reason}."
        run.event("run_failed", reason=reason)
        return run

    async def _answer(self, run: Run) -> str:
        """What the user asked for, in words, from the results. "" when there's nothing to go on, and the summary
        stands alone."""
        results: list[str] = []
        for n in reversed(run.plan.nodes):
            if n.type is NodeType.APPROVAL or run.outputs.get(n.id) is None:
                continue
            text = for_model(n.tool or n.id, run.outputs[n.id])
            if sum(map(len, results)) + len(text) > MAX_ANSWER_CHARS:
                break
            results.insert(0, text)
        if not results or run.llm_calls >= self.budget.max_llm_calls:
            return ""
        user = f"Request: {run.plan.request or run.plan.goal}\nNotes: {dumps(run.notes)}\n\nResults:\n" + "\n".join(results)
        try:
            out = await run.c.llm.json(purpose="answer", system=ANSWER_SYSTEM, user=user, schema=ANSWER_SCHEMA)
        except LLMError as e:
            run.event("answer_failed", error=str(e)[:200])
            return ""
        run.llm_calls += 1
        return str(out.get("reply") or "").strip()

    def _summary(self, run: Run, cancelled: bool = False, answer: str = "") -> str:
        done = [e for e in run.journal.entries if e.status in ("done", "irreversible")]
        undone = [e for e in run.journal.entries if e.status == "compensated"]
        lines = ["Cancelled." if cancelled else answer or "Done."]
        if done:
            lines.append("Changes made: " + ", ".join(f"{e.tool} ({e.branch or e.node})" for e in done) + ".")
        if undone:
            lines.append("Undone: " + ", ".join(f"{e.tool} ({e.branch or e.node})" for e in undone) + ".")
        if run.notes:
            lines.append("Notes: " + " | ".join(run.notes))
        return redact(" ".join(lines))


def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _from_history(plan: Plan, args: dict[str, Any]) -> bool:
    """The planner had earlier messages in view, and those can carry text from files and emails. So a value it wrote
    that the user didn't just say counts as data from elsewhere."""
    if not plan.saw_history:
        return False
    said = plan.request.casefold()
    return any(v.strip() and v.casefold() not in said for v in _flatten_strings(args) if not refs_in(v))


def _for_audit(value: Any) -> Any:
    text = redact(json.dumps(value, default=str))
    return text if len(text) <= MAX_AUDIT_CHARS else text[:MAX_AUDIT_CHARS] + " …"


def _repeatable(card: ToolCard) -> bool:
    """Running this twice does no harm, so a retry or a crash needs no thought."""
    b = card.binding
    return card.risk is Risk.READ or b.idempotent or b.saga.type is SagaType.RETRIABLE


def _step_key(node: PlanNode, branch: str | None) -> str:
    return f"step:{node.id}" + (f"#{branch}" if branch else "")


def _fingerprint(tool: str, args: dict[str, Any]) -> str:
    """An approval covers one tool with these arguments; anything else asks again."""
    return hashlib.sha256(json.dumps([tool, args], sort_keys=True, default=str).encode()).hexdigest()

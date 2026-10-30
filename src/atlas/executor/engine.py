"""DAG executor: waves of parallel nodes, preemptive checks, reactive repair,
approval pauses, and saga compensation.

Branches: a `foreach` node fans out over a list. Each element becomes a branch with a
context dict (`ctx`) that later foreach nodes inherit, so `${item.root}` is the original
element and `${item.<node_id>}` is that node's result for the same branch.
"""
from __future__ import annotations

import asyncio
import copy
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from atlas.adapters.base import Adapter, CallContext, NotConnected, Vault
from atlas.executor.journal import Journal, JournalEntry
from atlas.executor.reactive import (check_expected, check_postconditions, classify, repair)
from atlas.guardrails.output_guard import for_model, inspect_tool_output
from atlas.llm.base import LLM, LLMError, dumps
from atlas.llm.prompts import JUDGMENT_SCHEMA, JUDGMENT_SYSTEM
from atlas.models import NodeType, Plan, PlanNode, Principal, SagaType, ToolCard
from atlas.planner.refs import RefError, resolve
from atlas.planner.validate import ancestors, validate
from atlas.policy.engine import Effect, PolicyEngine
from atlas.registry.catalog import Catalog
from atlas.router.router import ToolRouter

DONE_STATES = {"done", "skipped"}


@dataclass
class Budget:
    max_tool_calls: int = 60
    max_llm_calls: int = 10
    max_seconds: float = 300.0


@dataclass
class Pending:
    kind: str                       # approval | question | connect
    node: str
    payload: dict[str, Any]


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
    approved: set[str] = field(default_factory=set)
    pending: Pending | None = None
    journal: Journal = field(default_factory=Journal)
    trace: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    tool_calls: int = 0
    llm_calls: int = 0
    started: float = field(default_factory=time.time)
    reply: str = ""
    memory: dict[str, Any] = field(default_factory=dict)

    def event(self, name: str, **data: Any) -> None:
        self.trace.append({"t": round(time.time() - self.started, 3), "event": name, **data})


class Executor:
    def __init__(self, *, catalog: Catalog, router: ToolRouter, policy: PolicyEngine, llm: LLM,
                 adapters: dict[str, Adapter], vault: Vault, budget: Budget | None = None,
                 retry_delay: float = 0.5, on_tool_result=None) -> None:
        self.catalog, self.router, self.policy, self.llm = catalog, router, policy, llm
        self.adapters, self.vault = adapters, vault
        self.budget = budget or Budget()
        self.retry_delay = retry_delay
        self.on_tool_result = on_tool_result      # hook: session cache stats
        self.runs: dict[str, Run] = {}

    # ================================================================ public API
    def start(self, principal: Principal, plan: Plan, session_id: str | None = None,
              memory: dict[str, Any] | None = None) -> Run:
        run = Run(principal=principal, plan=plan, session_id=session_id, memory=memory or {})
        run.state = {n.id: "pending" for n in plan.nodes}
        self.runs[run.id] = run
        run.event("run_started", goal=plan.goal, nodes=[n.id for n in plan.nodes])
        return run

    async def advance(self, run: Run) -> Run:
        """Run until done, failed, or paused (approval / question / connect)."""
        run.status, run.pending = "running", None
        while run.status == "running":
            if time.time() - run.started > self.budget.max_seconds:
                return self._fail(run, "time budget exceeded")
            ready = [n for n in run.plan.nodes if run.state[n.id] == "pending"
                     and all(run.state[d] in DONE_STATES for d in n.deps)]
            if not ready:
                if all(s in DONE_STATES for s in run.state.values()):
                    return self._finish(run)
                return self._fail(run, "no runnable steps left")
            work = [n for n in ready if n.type is not NodeType.APPROVAL]
            if not work:
                self._pause_for_approval(run, ready[0])
                return run
            results = await asyncio.gather(*(self._run_node(run, n) for n in work), return_exceptions=True)
            for n, res in zip(work, results):
                if isinstance(res, _Pause):
                    run.status, run.pending = "waiting", res.pending
                    run.event("paused", kind=res.pending.kind, node=res.pending.node)
                elif isinstance(res, Exception):
                    run.state[n.id] = "failed"
                    return self._fail(run, f"{n.id}: {type(res).__name__}: {res}")
        return run

    async def approve(self, run: Run, *, reject_branches: list[str] | None = None,
                      cancel: bool = False, grant: str | None = None) -> Run:
        """Resolve a pending approval. Rejected branches are compensated; cancel undoes everything."""
        if not run.pending or run.pending.kind != "approval":
            raise ValueError("run is not waiting for approval")
        node = run.pending.node
        run.event("approval_decision", node=node, reject=reject_branches or [], cancel=cancel)
        if cancel:
            await self._compensate(run, run.journal.entries, reason="user cancelled")
            run.status, run.pending = "cancelled", None
            run.reply = self._summary(run, cancelled=True)
            return run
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
                    self.policy.grant(run.principal.user_id, tool, grant, run.session_id)
        run.approved.add(node)
        run.state[node] = "done"
        run.outputs[node] = {"approved": True, "rejected": reject_branches or []}
        return await self.advance(run)

    async def answer(self, run: Run, text: str) -> Run:
        """Answer a pending question: the paused item is skipped with the user's note."""
        if not run.pending or run.pending.kind not in ("question", "connect"):
            raise ValueError("run is not waiting for an answer")
        p = run.pending
        if p.kind == "question" and p.payload.get("branch"):
            rec = run.partial.setdefault(p.node, {}).setdefault(p.payload["branch"], {
                "branch": p.payload["branch"], "ctx": p.payload.get("ctx", {}), "result": None})
            rec.update(status="skipped", note=f"user: {text}")
        run.notes.append(f"You said: {text}")
        run.event("user_answer", node=p.node, text=text)
        return await self.advance(run)

    async def undo(self, run: Run) -> list[str]:
        """User-triggered undo of a finished run."""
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

    async def _run_foreach(self, run: Run, node: PlanNode) -> None:
        scope = self._scope(run)
        items = resolve(node.foreach, scope)
        if not isinstance(items, list):
            raise RefError(f"{node.id}.foreach did not resolve to a list")
        recs = run.partial.setdefault(node.id, {})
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

        async def one(branch: str, ctx: dict[str, Any]) -> None:
            status, data, note = await self._step(run, node, branch=branch, ctx=ctx)
            recs[branch] = {"branch": branch, "ctx": {**ctx, node.id: data}, "result": data,
                            "status": status, "note": note}
            if note and status != "ok":
                run.notes.append(f"{node.id} {branch}: {note}")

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
        args = resolve(node.args, scope)
        card = self.catalog.get(run.principal.user_id, node.tool or "")
        if card is None:
            return "skipped", None, f"tool {node.tool} disappeared from the catalog"
        outcome, data = await self._invoke(run, node, card, args, branch)
        if outcome == "ok":
            return "ok", data, ""
        return await self._react(run, node, card, args, branch, ctx, outcome, data)

    # ================================================================ one tool call
    async def _invoke(self, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any],
                      branch: str | None) -> tuple[str, Any]:
        p = run.principal
        b = card.binding
        # ---- preemptive checks ----
        if run.tool_calls >= self.budget.max_tool_calls:
            return "budget", "tool call budget exhausted"
        if b.auth_ref and not self.vault.is_connected(p.user_id, b.auth_ref):
            raise _Pause(Pending("connect", node.id, {
                "app": card.app, "connect_url": self.vault.connect_url(p.user_id, b.auth_ref),
                "message": f"Connect {card.app} to continue."}))
        missing = [k for k in card.input_schema.get("required", []) if k not in args]
        if missing:
            return "bad_args", f"missing arguments: {missing}"
        decision = self.policy.evaluate(p, card, args, run.session_id)
        if decision.effect is Effect.DENY:
            run.event("policy_denied", node=node.id, tool=card.name, reasons=decision.reasons)
            return "denied", decision.reasons
        if decision.effect is Effect.ASK and not (ancestors(run.plan, node.id) & run.approved):
            run.event("policy_ask_unapproved", node=node.id, tool=card.name)
            return "needs_approval", decision.reasons
        # ---- backup (before-image) ----
        backup = None
        saga = b.saga
        if saga.backup_tool:
            bcard = self.catalog.get(p.user_id, saga.backup_tool)
            if bcard:
                bres = await self._call(run, bcard, resolve(saga.backup_args, {"args": args}))
                if not bres.ok:
                    return "backup_failed", bres.error
                backup = bres.data
        # ---- call with retries for transient errors ----
        attempt = 0
        while True:
            res = await self._call(run, card, args)
            outcome = classify(res.status, res.ok)
            if outcome != "transient" or attempt >= b.max_retries:
                break
            attempt += 1
            run.event("retry", node=node.id, branch=branch, attempt=attempt, status=res.status)
            await asyncio.sleep(self.retry_delay * (2 ** (attempt - 1)))
        if self.on_tool_result:
            self.on_tool_result(run.session_id, card.name, res.ok)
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

    async def _call(self, run: Run, card: ToolCard, args: dict[str, Any]):
        run.tool_calls += 1
        adapter = self.adapters[card.binding.kind]
        try:
            return await adapter.call(card, args, CallContext(principal=run.principal, vault=self.vault))
        except NotConnected as e:
            raise _Pause(Pending("connect", card.name, {"app": card.app, "connect_url": e.connect_url}))
        except asyncio.TimeoutError:
            from atlas.models import ToolResult
            return ToolResult(ok=False, error="timeout", status=504)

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
        # 2. pre-planned contingencies: zero LLM calls
        for c in node.contingencies:
            if c.on == outcome:
                patched = _merge(args, resolve(c.args_patch, self._scope(run, ctx)))
                run.event("contingency", node=node.id, branch=branch, on=outcome, note=c.note)
                o2, d2 = await self._invoke(run, node, card, patched, branch)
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
            dec = await repair(self.llm, goal=run.plan.goal, node_id=node.id, intent=node.intent or node.capability,
                               tool=card.name, args=args, outcome=outcome, error=data,
                               downstream=sorted(run.plan.descendants(node.id)), inputs=inputs)
        except LLMError as e:
            return "skipped", None, f"{outcome}; repair failed: {e}"
        run.event("repair_decision", node=node.id, branch=branch, action=dec.action, reason=dec.reason)

        if dec.action == "retry_with_args" and dec.args is not None:
            o, d = await self._invoke(run, node, card, _merge(args, dec.args), branch)
            return ("ok", d, "") if o == "ok" else ("skipped", None, f"{outcome}, retry failed: {o}")
        if dec.action == "swap_tool" and dec.capability:
            alt = self.router.resolve_capability(run.principal, dec.capability)
            if alt and alt.name != card.name and self.policy.can_offer(run.principal, alt) and alt.risk == card.risk:
                o, d = await self._invoke(run, node, alt, dec.args or args, branch)
                if o == "ok":
                    return "ok", d, f"used {alt.name} instead of {card.name}"
            return "skipped", None, f"{outcome}; no suitable alternative tool"
        if dec.action == "patch_subtree" and dec.nodes:
            ok, why = self._patch(run, node, branch, ctx or {}, dec.nodes)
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

    def _patch(self, run: Run, failed: PlanNode, branch: str | None, ctx: dict[str, Any],
               raw_nodes: list[dict[str, Any]]) -> tuple[bool, str]:
        """Splice replacement nodes for one branch. Blast radius: they depend on the failed
        node, run once for this branch, and may not touch other nodes."""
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
        trial = Plan(goal=run.plan.goal, nodes=copy.deepcopy(run.plan.nodes) + new_nodes)
        for n in new_nodes:
            if n.rejoin:
                trial.node(n.rejoin).deps.append(n.id)       # the rejoin point waits for the patch
        for n in trial.nodes:
            if n.id in id_map.values() and n.type is NodeType.TOOL:
                card = self.router.resolve_capability(run.principal, n.capability, n.intent)
                n.tool = card.name if card else None
        errors = [e for e in validate(trial, run.principal, self.catalog, self.policy)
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
        out = await self.llm.json(purpose=f"judgment:{node.id}", system=JUDGMENT_SYSTEM, user=user,
                                  schema=JUDGMENT_SCHEMA, small=True)
        run.event("judgment", node=node.id, output=out)
        return out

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
            "items": shown, "notes": list(run.notes), "undoable_so_far": undoable,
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
            card = self.catalog.get(run.principal.user_id, e.compensate_tool or "")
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
        return report

    # ================================================================ helpers
    def _scope(self, run: Run, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
        scope = dict(run.outputs)
        if ctx is not None:
            scope["item"] = ctx
        return scope

    def _finish(self, run: Run) -> Run:
        run.status = "done"
        run.reply = self._summary(run)
        run.event("run_done", tool_calls=run.tool_calls, llm_calls=run.llm_calls)
        return run

    def _fail(self, run: Run, reason: str) -> Run:
        run.status = "failed"
        run.notes.append(reason)
        run.reply = f"I couldn't finish: {reason}."
        run.event("run_failed", reason=reason)
        return run

    def _summary(self, run: Run, cancelled: bool = False) -> str:
        done = [e for e in run.journal.entries if e.status in ("done", "irreversible")]
        undone = [e for e in run.journal.entries if e.status == "compensated"]
        lines = ["Cancelled." if cancelled else "Done."]
        if done:
            lines.append("Changes made: " + ", ".join(f"{e.tool} ({e.branch or e.node})" for e in done) + ".")
        if undone:
            lines.append("Undone: " + ", ".join(f"{e.tool} ({e.branch or e.node})" for e in undone) + ".")
        if run.notes:
            lines.append("Notes: " + " | ".join(run.notes))
        return " ".join(lines)


def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out

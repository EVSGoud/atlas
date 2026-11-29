"""DAG executor: waves of parallel nodes, preemptive checks, reactive repair,
approval pauses, and saga compensation.

Branches: a `foreach` node fans out over a list. Each element becomes a branch with a
context dict (`ctx`) that later foreach nodes inherit: `${item.field}` is a field of the original element
(`${item.root}` is the element itself, which is how a plain value is read) and `${item.<node_id>}` is that
node's result for the same branch.

The Executor is assembled from parts, one file each (see services/run/__init__.py)."""
from __future__ import annotations

import asyncio
import time
from typing import Any

from atlas.domain.models import NodeType, Plan, PlanNode, Principal
from atlas.domain.refs import refs_in
from atlas.services.elicit import LiveQuestions
from atlas.services.run.approvals import Approvals
from atlas.services.run.calls import Calls
from atlas.services.run.checkpoints import Checkpoints
from atlas.services.run.finish import Finishing
from atlas.services.run.helpers import (
    _one_pause,
)
from atlas.services.run.judgment import Judgment
from atlas.services.run.limits import (
    DONE_STATES,
    ELICIT_WAIT_S,
    RESERVED_FOR_ANSWER,
)
from atlas.services.run.questions import Questions
from atlas.services.run.state import Budget, Pending, Run, RunContext, _Pause, tokens_used
from atlas.services.run.steps import Steps


class Executor(Steps, Calls, Questions, Approvals, Checkpoints, Judgment, Finishing):
    """Stateless between calls: runs are loaded, advanced with a RunContext, and saved."""

    def __init__(self, *, budget: Budget | None = None, retry_delay: float = 0.5,
                 connect_mode: str = "at_step", confirm_outbound: bool = True, quick_reply: bool = True,
                 elicit_wait_s: float = ELICIT_WAIT_S) -> None:
        self.budget = budget or Budget()
        # how long a tool's question is held open for the person's answer, before the run pauses with it saved.
        # 0: always pause (a run working in another process than the one answers reach, e.g. cloud workers)
        self.elicit_wait_s = elicit_wait_s
        self.live = LiveQuestions()
        self.quick_reply = quick_reply            # no model call for the reply of a run that only did what was asked
        self.retry_delay = retry_delay
        self.connect_mode = connect_mode          # at_step: ask when a step needs the app; upfront: before any work
        self.confirm_outbound = confirm_outbound  # see Settings.confirm_outbound


    def _spent(self, run: Run) -> str:
        """Why no more working model calls may start (a reasoning step, a rethink, a redraft), or "" when they may.
        The answer is kept back from both limits, so a run that ran out can still say what it did."""
        if run.llm_calls >= self.budget.max_llm_calls - RESERVED_FOR_ANSWER:
            return "out of model calls for this request"
        limit = run.max_tokens or self.budget.max_tokens
        if tokens_used(run) >= limit:
            return f"used its model budget for this request ({limit:,} tokens)"
        return ""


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
        # an MCP server's sign-in is named after the server's id (mcp-…): the person knows it by its app name
        named = {r: next((t.app for t in run.c.tools.all() if t.binding.auth_ref == r), r) if r.startswith("mcp-") else r
                 for r in refs}
        lines = [f"{verb.get(how[r], 'Connect')} {named[r]}" for r in refs]
        message = (f"{reason}. " if reason else "") + "; ".join(lines) + " to continue."
        return Pending("connect", node, {"apps": refs, "app": refs[0], "how": how, "connect_urls": urls, "names": named,
                                         "connect_url": urls[refs[0]], "reason": reason, "message": message})


    # ================================================================ public API
    def start(self, principal: Principal, plan: Plan, session_id: str | None = None,
              memory: dict[str, Any] | None = None, run_id: str | None = None) -> Run:
        """A new run for a plan, every step pending."""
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
                return await self._fail(run, "time budget exceeded")
            ready = [n for n in run.plan.nodes if run.state[n.id] == "pending"
                     and all(run.state[d] in DONE_STATES for d in n.deps)]
            if not ready:
                if all(s in DONE_STATES for s in run.state.values()):
                    return await self._finish(run)
                return await self._fail(run, "no runnable steps left")
            if self._skip_blocked(run, ready):
                continue
            work = [n for n in ready if n.type is not NodeType.APPROVAL]
            if not work:
                self._pause_for_approval(run, ready[0])
                return run
            t0, waited = time.time(), run.waiting_s
            run.active = {n.id for n in work}
            results = await asyncio.gather(*(self._run_node(run, n) for n in work), return_exceptions=True)
            run.active = set()
            run.worked += time.time() - t0 - (run.waiting_s - waited)    # waiting on the person isn't working
            pauses = [r.pending for r in results if isinstance(r, _Pause)]
            connects = [p for p in pauses if p.kind == "connect"]
            if len(connects) > 1:          # parallel steps needing different apps: ask for all of them at once
                refs = list(dict.fromkeys(ref for p in connects for ref in p.payload["apps"]))
                merged = self._connect(run, connects[0].node, refs, connects[0].payload.get("reason", ""))
                pauses = [merged] + [p for p in pauses if p.kind != "connect"]
            for n, res in zip(work, results):
                if isinstance(res, Exception) and not isinstance(res, _Pause):
                    run.state[n.id] = "failed"
                    return await self._fail(run, f"{n.id}: {type(res).__name__}: {res}")
            if pauses:
                run.status, run.pending = "waiting", _one_pause(pauses)
                run.event("paused", kind=run.pending.kind, node=run.pending.node,
                          calls=len(run.pending.payload.get("calls") or []))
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


    async def stop(self, run: Run, ctx: RunContext) -> Run:
        """Stop a run that's waiting on the user, whatever it's waiting for: what it changed is undone where it can be,
        the same as cancelling at an approval."""
        run.ctx = ctx
        if not run.pending:
            raise ValueError("run is not waiting")
        run.event("stopped", node=run.pending.node, kind=run.pending.kind)
        await self._compensate(run, run.journal.entries, reason="user stopped it")
        run.status, run.pending = "cancelled", None
        run.reply = self._summary(run, cancelled=True)
        return run


    async def undo(self, run: Run, ctx: RunContext) -> list[str]:
        """User-triggered undo of a finished run."""
        run.ctx = ctx
        report = await self._compensate(run, run.journal.entries, reason="user undo")
        run.event("undo", report=report)
        return report

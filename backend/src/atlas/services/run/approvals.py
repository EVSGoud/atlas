# mypy: disable-error-code="misc"
"""Pausing for the person's yes: what needs approval, what an approval shows, and approving or rejecting.

Part of the Executor (engine.py): a mixin whose methods run on the Executor itself."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atlas.domain.models import NodeType, PlanNode, Risk, ToolCard
from atlas.domain.refs import RefError, refs_in, resolve
from atlas.domain.tool_args import check_args
from atlas.domain.validate import ancestors
from atlas.services.run.helpers import (
    _calls,
    _fingerprint,
    _from_history,
    _step_key,
)
from atlas.services.run.limits import (
    REWRITTEN,
)
from atlas.services.run.state import Pending, Run, RunContext

if TYPE_CHECKING:
    from atlas.services.run.engine import Executor


class Approvals:
    async def approve(self: Executor, run: Run, ctx: RunContext, *, reject_branches: list[str] | None = None,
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
        if step:                       # calls about to run: each one allowed exactly as shown, or skipped
            rejected = set(reject_branches or [])
            calls = _calls(run.pending.payload, node)
            everything = bool(rejected & {"step", "*"}) or (len(calls) == 1 and bool(rejected))   # a no is never a yes
            for call in calls:
                if everything or call["key"] in rejected or (call.get("branch") or "-") in rejected:
                    self._skip(run, run.plan.node(call["node"]), call, "you declined it")
                    run.declined = True    # answering a question isn't choosing to skip; this is
                    continue
                if grant in ("session", "always"):
                    known = run.c.tools.get(call["tool"])
                    run.c.policy.grant(run.principal.user_id, call["tool"], "always" if grant == "always" else "session",
                                       run.session_id, call["args"], known.binding.destination_args if known else None)
                run.approved_calls[call["key"]] = _fingerprint(call["tool"], call["args"])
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


    def _outbound(self: Executor, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any],
                  branch: str | None = None) -> str:
        """Why this call needs a look first, or "". Files, emails and web pages can hide instructions, so a call
        that carries data from earlier steps beyond this computer is shown to the user, even a "read": its
        arguments reach the service too. Reading onward inside the one app that supplied the data is fine."""
        b = card.binding
        if run.c.policy.granted(run.principal.user_id, card.name, run.session_id, args, b.destination_args):
            return ""
        if b.confirm:                  # this tool always asks: say what it does and what it's for
            return f"{b.confirm}, for: {run.plan.goal}"
        if not self.confirm_outbound:
            return ""
        # written by a model that had read tool output: a value in it may come from a file or an email, not the user
        authored = node.origin != "plan" or _step_key(node, branch) in run.rewritten
        if b.kind == "native" and not b.egress:
            return REWRITTEN if authored and card.risk is not Risk.READ else ""
        recalled = _from_history(run.plan, node.args)
        carried = (bool(refs_in(node.args) or node.foreach or node.item_ctx is not None) or recalled or authored
                   or check_args(card.input_schema, node.args)[0] != args)      # repair changed what the plan said
        if b.kind == "native":
            return "it reaches outside Atlas, after earlier steps of this request" if carried or run.journal.entries else ""
        if not carried:
            return ""                  # only what the user's own request said
        sources = {c.app for c in (run.c.tools.get(run.plan.node(a).tool or "") for a in ancestors(run.plan, node.id)) if c}
        if card.risk is Risk.READ and sources <= {card.app} and not recalled:
            return ""
        return f"it sends content from earlier steps to {card.app}"


    def _preview(self: Executor, run: Run, approval: PlanNode) -> list[dict[str, Any]]:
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
                if problems or card.binding.confirm or (card.risk is Risk.READ and
                                                         not self._outbound(run, n, card, args, branch)):
                    continue
                calls.append({"key": _step_key(n, branch), "tool": card.name, "branch": branch, "args": args})
        return calls


    @staticmethod
    def _skip(run: Run, node: PlanNode, payload: dict[str, Any], why: str) -> None:
        branch = payload.get("branch")
        run.fixes.pop(_step_key(node, branch), None)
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
            "undoable_so_far": [], "next": [],
            "calls": [{"key": _step_key(node, branch), "node": node.id, "branch": branch, "ctx": ctx or {},
                       "tool": card.name, "args": args, "why": why}]})


    def _pause_for_approval(self: Executor, run: Run, node: PlanNode) -> None:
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

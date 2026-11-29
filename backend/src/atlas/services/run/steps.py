# mypy: disable-error-code="misc"
"""Running the plan's nodes: a step, a loop over items (foreach) and its branches, and recording what each produced.

Part of the Executor (engine.py): a mixin whose methods run on the Executor itself."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from atlas.domain.models import NodeType, PlanNode
from atlas.domain.refs import RefError, refs_in, resolve
from atlas.services.run.helpers import (
    _candidates,
    _one_pause,
    _step_key,
    _with_pick,
)
from atlas.services.run.limits import (
    GONE,
    HELD,
    MAX_LOOP_RETHINKS,
    MAX_STALE,
    RERUN,
    RETHINK,
)
from atlas.services.run.state import Run, _Deferred, _Held, _Pause, _Stale

if TYPE_CHECKING:
    from atlas.services.run.engine import Executor


class Steps:
    # ================================================================ nodes
    async def _run_node(self: Executor, run: Run, node: PlanNode) -> None:
        run.event("node_start", node=node.id, type=node.type.value, tool=node.tool)
        broken = ""
        if node.foreach:
            try:
                await self._run_foreach(run, node)
            except RefError as e:      # its list isn't there, or isn't a list: decide like any broken reference
                broken = f"{e}; 'foreach' needs a list from an earlier step"
        if not node.foreach or broken:
            ctx = node.item_ctx
            if broken:
                card = run.c.tools.get(node.tool or "") if node.type is NodeType.TOOL else None
                known = {k: v for k, v in node.args.items() if not refs_in(v)}
                status, data, note = (await self._react(run, node, card, known, None, None, "bad_ref", broken)
                                      if card else ("skipped", None, broken))
            else:
                status, data, note = await self._run_step(run, node, branch=node.branch, ctx=ctx)
            if status == GONE:         # an edit took this step out of the plan while it waited
                run.state.pop(node.id, None)
                run.event("node_removed", node=node.id)
                return await self._flush(run)
            if status == "edited":     # a rethink rewrote this very step: it runs again as written, once it's ready
                run.begun.discard(node.id)
                if any(n.id == node.id for n in run.plan.nodes):
                    run.state[node.id] = "pending"
                else:
                    run.state.pop(node.id, None)
                run.outputs.pop(node.id, None)
                run.event("node_edited", node=node.id, note=note[:300])
                return await self._flush(run)
            if status != "ok":
                run.notes.append(f"{node.id}: {note}")
            run.outputs[node.id] = data
            if status == "skipped" and not node.branch:
                run.state[node.id] = "skipped"
                run.event("node_skipped", node=node.id)
                return await self._flush(run)
            if node.branch and node.item_ctx is not None:
                rec: dict[str, Any] = {"branch": node.branch, "ctx": {**node.item_ctx, node.id: data},
                       "result": data, "status": "ok" if status == "ok" else status, "note": note}
                run.outputs[node.id] = [rec]
                if node.rejoin and status == "ok":
                    # this branch re-enters the original plan at `rejoin`, as if that node produced it
                    joined = dict(rec, ctx={**rec["ctx"], node.rejoin: data})
                    run.partial.setdefault(node.rejoin, {})[node.branch] = joined
        if not any(n.id == node.id for n in run.plan.nodes):      # removed while its items ran
            run.state.pop(node.id, None)
            return await self._flush(run)
        run.state[node.id] = "done"
        run.event("node_done", node=node.id)
        await self._flush(run)


    async def _flush(self: Executor, run: Run) -> None:
        """A call with side effects just finished: save it now, so a crash can't lose it (or its undo)."""
        if run.unsaved:
            await self._save(run)


    def _branches(self: Executor, run: Run, node: PlanNode) -> list[tuple[str, dict[str, Any]]]:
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


    async def _run_foreach(self: Executor, run: Run, node: PlanNode) -> None:
        recs = run.partial.setdefault(node.id, {})
        jobs = self._branches(run, node)
        run.fanout[node.id] = len(jobs) + sum(1 for r in recs.values() if r.get("status") != "pending")

        deferred: list[_Deferred] = []
        while jobs:
            deferred.clear()
            run.tripped.discard(node.id)

            async def one(branch: str, ctx: dict[str, Any], step: PlanNode = node) -> None:
                status, data, note = await self._run_step(run, step, branch=branch, ctx=ctx)
                if status == GONE or status == HELD:      # taken out of the plan / waiting for the loop's decision
                    return
                if status == RETHINK:                     # failed: decided below, when no item of this loop is running
                    deferred.append(data)
                    return
                await self._record(run, step, recs, branch, ctx, status, data, note)

            results = await asyncio.gather(*(one(b, c) for b, c in jobs), return_exceptions=True)
            run.tripped.discard(node.id)                  # nothing of this loop is running now
            run.outputs[node.id] = list(recs.values())
            for r in results:
                if isinstance(r, BaseException) and not isinstance(r, _Pause):
                    raise r
            pauses = [r.pending for r in results if isinstance(r, _Pause)]
            if pauses:
                raise _Pause(_one_pause(pauses))
            if not deferred:
                break
            now = await self._decide_loop(run, node, deferred, recs)
            run.outputs[node.id] = list(recs.values())
            if now is None:                               # an edit took the step out of the plan
                return
            node = now
            jobs = self._branches(run, node)              # the held items, and every item a rewritten step must redo


    async def _record(self: Executor, run: Run, node: PlanNode, recs: dict[str, dict[str, Any]], branch: str,
                      ctx: dict[str, Any] | None, status: str, data: Any, note: str) -> None:
        recs[branch] = {"branch": branch, "ctx": {**(ctx or {}), node.id: data}, "result": data,
                        "status": status, "note": note}
        if note and status != "ok":
            run.notes.append(f"{node.id} {branch}: {note}")
        await self._flush(run)


    async def _decide_loop(self: Executor, run: Run, node: PlanNode, deferred: list[_Deferred],
                           recs: dict[str, dict[str, Any]]) -> PlanNode | None:
        """What goes wrong for one item of a loop usually goes wrong for all of them, so a round of a loop never decides
        while it is running: items that fail are kept, items that hadn't started wait (_Held), and when the round has
        finished the failures are decided one at a time, with nothing of this loop running, so nothing can race
        the decision. A rewrite of the step sends every item not yet done back through it, with no model call of its
        own. A loop step costs at most MAX_LOOP_RETHINKS decisions; the items left after that say so, they aren't
        dropped silently. Returns the step as the plan has it now, or None when it was removed."""
        spent = f"loop:{node.id}"
        for d in deferred:
            if run.checks.get(spent, 0) >= MAX_LOOP_RETHINKS:
                run.event("loop_gave_up", node=node.id, branch=d.branch)
                await self._record(run, node, recs, d.branch, d.ctx, "skipped", None,
                                   f"{d.outcome}; this step has been rethought {MAX_LOOP_RETHINKS} times already")
                continue
            run.checks[spent] = run.checks.get(spent, 0) + 1
            key = _step_key(node, d.branch)
            run.deciding.add(key)                         # its own retries are decided in place, they don't queue again
            try:
                status, data, note = await self._checkpoint(run, node, d.card, d.args, d.branch, d.ctx, d.outcome,
                                                            d.data, d.last)
            finally:
                run.deciding.discard(key)
            if status == RERUN:                           # the step was rewritten: the other failures are out of date
                break
            await self._record(run, node, recs, d.branch, d.ctx, status, data, note)
        return next((n for n in run.plan.nodes if n.id == node.id), None)


    async def _step(self: Executor, run: Run, node: PlanNode, *, branch: str | None,
                    ctx: dict[str, Any] | None) -> tuple[str, Any, str]:
        """One invocation of a node (one branch). Returns (status, data, note). It runs the step as the plan has it
        now: the object it was started with may be older than an edit that landed while it waited."""
        current = next((n for n in run.plan.nodes if n.id == node.id), None)
        if current is None:
            return GONE, None, "the plan changed and this step is no longer in it"
        node = current
        scope = self._scope(run, ctx)
        if node.type is NodeType.JUDGMENT:
            run.begun.add(node.id)         # no wait between here and its model call
            return await self._judgment(run, node, scope, branch, ctx)
        card = run.c.tools.get(node.tool or "")
        if card is None:
            return "skipped", None, f"tool {node.tool} disappeared from the catalog"
        key = _step_key(node, branch)
        fix = run.fixes.get(key)
        if fix and (fixed := run.c.tools.get(fix["tool"])):    # a checkpoint's call, back from an approval: run that one
            outcome, data = await self._invoke(run, node, fixed, fix["args"], branch, ctx)
            run.fixes.pop(key, None)
            if outcome == "ok":
                return "ok", data, "" if fixed.name == card.name else f"used {fixed.name} instead of {card.name}"
            return await self._react(run, node, fixed, fix["args"], branch, ctx, outcome, data,
                                     last=f"your fix ran and gave: {outcome}")
        node_args = _with_pick(node.args, run.picks.get(key))
        if key not in run.picks and (candidates := _candidates(node_args, scope, run)) is not None:
            return await self._react(run, node, card, node_args, branch, ctx, "ambiguous", candidates)
        try:
            args = resolve(node_args, scope)
        except RefError as e:          # an earlier step didn't return what this one expected: repair works out what to do
            known = {k: v for k, v in node_args.items() if not refs_in(v)}
            return await self._react(run, node, card, known, branch, ctx, "bad_ref", str(e))
        outcome, data = await self._invoke(run, node, card, args, branch, ctx)
        if outcome == "ok":
            return "ok", data, ""
        return await self._react(run, node, card, args, branch, ctx, outcome, data)


    # ================================================================ one tool call
    async def _run_step(self: Executor, run: Run, node: PlanNode, *, branch: str | None,
                        ctx: dict[str, Any] | None) -> tuple[str, Any, str]:
        """`_step`, started again from the plan as it is now if an edit landed between this step's arguments being worked
        out and its call beginning. Every restart took a plan change, and those are capped."""
        for _ in range(MAX_STALE):
            try:
                return await self._step(run, node, branch=branch, ctx=ctx)
            except _Stale:
                run.inflight.pop(_step_key(node, branch), None)      # "on record before it starts" never started
                run.unsaved = True
            except _Held:
                run.inflight.pop(_step_key(node, branch), None)
                run.unsaved = True
                return HELD, None, ""
        return "skipped", None, "the plan kept changing under this step"

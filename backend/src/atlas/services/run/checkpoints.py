# mypy: disable-error-code="misc"
"""After a step: checking its result, repairing a failed call (react), and rethinking or patching the rest of the plan.

Part of the Executor (engine.py): a mixin whose methods run on the Executor itself."""
from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any

from atlas.domain.guardrails.output_guard import clean_text, for_model
from atlas.domain.models import NodeType, PlanNode, ToolCard
from atlas.domain.refs import RefError, resolve
from atlas.domain.validate import validate
from atlas.infra.llm.base import LLMError, dumps
from atlas.infra.llm.outputs import room
from atlas.infra.llm.prompts import (
    REPAIR_SCHEMA,
    REPAIR_SYSTEM,
)
from atlas.services.menu import render
from atlas.services.reactive import repair
from atlas.services.run.helpers import (
    _fingerprint,
    _join_menu,
    _menu,
    _merge,
    _offered,
    _own_edits,
    _repeatable,
    _safe_question,
    _step_key,
    _tools_block,
    _upstream_done,
    _view,
)
from atlas.services.run.limits import (
    MAX_CHECKS_PER_STEP,
    MAX_PATCH_NODES,
    MAX_STALLED,
    RERUN,
    RETHINK,
    UNSURE,
)
from atlas.services.run.state import Pending, Run, _Deferred, _Pause

if TYPE_CHECKING:
    from atlas.services.run.engine import Executor


class Checkpoints:
    # ================================================================ reactive
    async def _react(self: Executor, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any],
                     branch: str | None, ctx: dict[str, Any] | None, outcome: str,
                     data: Any, last: str | None = None) -> tuple[str, Any, str]:
        run.event("reactive", node=node.id, branch=branch, outcome=outcome)
        # 1. rules: things no model should decide
        if outcome == "suspicious":
            raise _Pause(Pending("question", node.id, {
                "branch": branch, "ctx": ctx or {},
                "why": f"what {card.app} returned looked like instructions to the assistant, so it was set aside "
                       f"and nothing in it was used",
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
        if branch is not None and node.item_ctx is None and _step_key(node, branch) not in run.deciding:
            run.tripped.add(node.id)    # an item of a loop: decided when the round is over (see _decide_loop)
            return RETHINK, _Deferred(branch, ctx, card, args, outcome, data, last), outcome
        return await self._checkpoint(run, node, card, args, branch, ctx, outcome, data, last)


    def _wrong_for_all(self: Executor, run: Run, node: PlanNode, outcome: str) -> bool:
        """A loop step is wrong for every item alike: none of its items has worked. For a reference that can't be
        filled in, code can also check that none of the items still to run can fill it in. Otherwise the problem is one
        item's, and rewriting the step would change the rest."""
        current = next((n for n in run.plan.nodes if n.id == node.id), None)
        if current is None:
            return False
        if any(r.get("status") == "ok" for r in run.partial.get(node.id, {}).values()):
            return False
        if outcome != "bad_ref":
            return True                    # nothing has worked yet: the step is the suspect, not one item
        try:
            jobs = self._branches(run, current)
        except RefError:
            return True                    # the list itself is what's wrong
        for _, ctx in jobs:
            try:
                resolve(current.args, self._scope(run, ctx))
            except RefError:
                continue
            return False                   # it fills in for this item: the step is fine as it is
        return True


    async def _checkpoint(self: Executor, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any],
                          branch: str | None, ctx: dict[str, Any] | None, outcome: str, data: Any,
                          last: str | None = None) -> tuple[str, Any, str]:
        """3. the rethink: a model decides what to do about this step with the whole run in front of it, and may change
        anything not yet run (retry, another tool, new or rewritten steps, a whole new plan for the rest), ask the user,
        or stop. It isn't limited in how it tries, only in going round in circles (see MAX_STALLED). `last` says why
        its previous decision didn't work."""
        key = _step_key(node, branch)
        if run.checks.get(key, 0) >= MAX_CHECKS_PER_STEP:
            return "skipped", None, f"{outcome}; still not resolved after {MAX_CHECKS_PER_STEP} tries" + (
                f" ({last})" if last else "")
        if why := self._spent(run):
            return "skipped", None, f"{outcome}; {why}"
        up = _upstream_done(run, node)
        if key in run.upstream and up > run.upstream[key]:
            run.stalls[key] = 0        # something this step waits on got done since its last rethink: that's progress
        run.upstream[key] = up
        run.stalls[key] = run.stalls.get(key, 0) + 1
        if run.stalls[key] > MAX_STALLED:      # this step is going nowhere: it's dropped, the rest of the run carries on
            return "skipped", None, f"{outcome}; it tried {MAX_STALLED} times without getting further"
        if run.stalls[key] == MAX_STALLED:
            last = (f"{last}. " if last else "") + (f"This is the last try: {MAX_STALLED - 1} attempts in a row "
                                                    f"haven't got anywhere. Do something different, ask, or stop.")
        run.checks[key] = run.checks.get(key, 0) + 1
        run.llm_calls += 1
        cap = room(run.c.llm, REPAIR_SYSTEM, json.dumps(REPAIR_SCHEMA))      # what the prompt may hold besides its rules
        head, view = _view(run, node.id, cap * 3 // 10)
        if ctx:
            view.insert(0, for_model("the item this step is working on", ctx))
        reach = await self._reach(run, f"{node.intent or node.capability}. {outcome}")
        tools = _tools_block(run, reach, [card.name, *(n.tool for n in run.plan.nodes if n.tool)], cap * 3 // 10)
        try:
            dec = await repair(run.c.llm, node_id=node.id, branch=branch, tool=card.name, args=args, outcome=outcome,
                               error=data, view_head=head, view=view, answer=run.answers.pop(key, None), last=last,
                               tools=tools, how=(render([card]) or [""])[0],
                               actions=_offered(branch))
        except LLMError as e:
            return "skipped", None, f"{outcome}; couldn't decide what to do: {e}"
        run.llm_calls += dec.calls - 1
        run.event("repair_decision", node=node.id, branch=branch, action=dec.action, reason=dec.reason)
        detail = {"args": dec.args, "pick": dec.pick, "tool": dec.capability, "edits": dec.edits,
                  "steps": len(dec.nodes or []) or None}
        run.attempts.append(f"{node.id}{f' {branch}' if branch else ''} ({outcome}): {dec.action} "
                            f"{clean_text(dumps({k: v for k, v in detail.items() if v is not None}), 300)}"
                            f" because {clean_text(dec.reason, 200)}")

        async def again(why: str) -> tuple[str, Any, str]:
            """The decision couldn't be carried out: decide again, told why (loops are still caught)."""
            run.event("repair_unworkable", node=node.id, branch=branch, action=dec.action, why=why[:300])
            run.attempts.append(f"  -> that couldn't be done: {clean_text(why, 300)}")
            return await self._checkpoint(run, node, card, args, branch, ctx, outcome, data,
                                          last=f"{dec.action} couldn't be done: {why}")

        tried = _fingerprint(f"{key}|{dec.action}", {"args": dec.args, "pick": dec.pick, "capability": dec.capability,
                                                       "question": dec.question, "nodes": dec.nodes, "edits": dec.edits})
        if tried in run.tried:         # the same decision again: it didn't work the first time
            return await again("that exact decision was already tried, and it didn't work")
        run.tried.append(tried)

        if dec.action == "pick":
            if outcome == "ambiguous" and isinstance(dec.pick, int) and 0 <= dec.pick < len(data):
                run.picks[key] = dec.pick
                run.event("picked", node=node.id, branch=branch, index=dec.pick)
                return await self._step(run, node, branch=branch, ctx=ctx)
            return await again(f"there's no candidate {dec.pick} to pick" if outcome == "ambiguous"
                               else "there are no candidates to pick from here")
        if dec.action in ("replan", "edit_plan"):
            if branch is not None:
                if not (dec.action == "edit_plan" and _own_edits(dec.edits, node.id)):
                    return await again("this step repeats for each item: change the step itself (edit_plan, only "
                                       "set_args or replace on this step), or just this item's work with "
                                       "patch_subtree or retry_with_args")
                # its own references are wrong for every item (code checks that: the model may only think so)
                if not self._wrong_for_all(run, node, outcome):
                    return await again("some of this step's items have worked as it is, so rewriting the step would "
                                       "change those too. Fix this item only: retry_with_args, patch_subtree "
                                       "or skip_with_note")
                ok, why, _ = await self._reshape(run, node, dec.reason, edits=dec.edits)
                if not ok:
                    run.event("replan_rejected", node=node.id, reason=why)
                    return await again(f"the changed step was rejected: {why}")
                run.stalls.pop(key, None)
                return RERUN, None, dec.reason
            ok, why, touched = await self._reshape(run, node, dec.reason, nodes=dec.nodes, edits=dec.edits)
            if not ok:
                run.event("replan_rejected", node=node.id, reason=why)
                return await again(f"the changed plan was rejected: {why}")
            run.stalls.pop(key, None)  # a changed plan is a fresh start for this step (the shape check stops repeats)
            if dec.action == "edit_plan" and touched:
                return "edited", None, dec.reason       # this step itself changed: it runs again as rewritten
            return "skipped", None, f"the plan changed: {dec.reason}"
        if dec.action == "retry_with_args" and dec.args is not None:
            given, why = self._written(run, ctx, dec.args)
            if why:
                return await again(why)
            retry = _merge(args, given)
            if retry == args:
                return await again("those are the same arguments that just failed")
            return await self._try(run, node, card, retry, branch, ctx, rewritten=True,
                                   what=f"retried with {clean_text(dumps(dec.args), 200)}")
        if dec.action == "swap_tool" and dec.capability:
            alt = await run.c.router.resolve_capability(dec.capability, within=reach)
            if not (alt and alt.name != card.name and run.c.router.offerable(alt)):
                return await again(f"no tool available here does {clean_text(dec.capability, 80)!r}")
            _join_menu(run, [alt.name])
            # a different tool is a different action, whatever it's given: its call counts as written by the model
            given, why = self._written(run, ctx, dec.args) if dec.args else (args, "")
            if why:
                return await again(why)
            return await self._try(run, node, alt, given, branch, ctx, rewritten=True,
                                   what=f"used {alt.name}", instead=card.name)
        if dec.action == "patch_subtree" and dec.nodes:
            ok, why = await self._patch(run, node, branch, ctx or {}, dec.nodes)
            if ok:
                return "rerouted", None, dec.reason
            run.event("patch_rejected", node=node.id, reason=why)
            return await again(f"the replacement steps were rejected: {why}")
        if dec.action == "skip_with_note":
            return "skipped", None, dec.reason
        if dec.action == "stop":
            return self._halt(run, dec.reason or "nothing more could be done")
        if dec.action == "ask_user":
            raise _Pause(Pending("question", node.id, {"branch": branch, "ctx": ctx or {}, "then": "checkpoint",
                                                       **_safe_question(node, dec.question or dec.reason,
                                                                        dec.options or [])}))
        return "skipped", None, f"{outcome}; {dec.reason or 'no way forward'}"


    @staticmethod
    def _halt(run: Run, why: str) -> tuple[str, Any, str]:
        """Stop working on this request: steps not started are left, with a note, and the run finishes and says what
        was and wasn't done. Steps already under way finish."""
        for n in run.plan.nodes:
            if run.state.get(n.id) == "pending" and n.id not in run.active:
                run.state[n.id], run.outputs[n.id] = "skipped", None
        run.notes.append(f"Stopped: {why}")
        run.event("halted", reason=why[:300])
        return "skipped", None, f"stopped: {why}"


    async def _try(self: Executor, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any], branch: str | None,
                   ctx: dict[str, Any] | None, *, rewritten: bool, what: str,
                   instead: str | None = None) -> tuple[str, Any, str]:
        """Carry out a checkpoint's call. It's kept until it has run, so when it stops for approval, the approval
        shows this call and this call is what runs after it (not the step's original one again). If it fails too,
        the checkpoint hears what it gave."""
        key = _step_key(node, branch)
        if rewritten:
            run.rewritten.append(key)
        run.fixes[key] = {"tool": card.name, "args": args}
        o, d = await self._invoke(run, node, card, args, branch, ctx)
        run.fixes.pop(key, None)
        if o == "ok":
            return "ok", d, f"used {card.name} instead of {instead}" if instead else ""
        run.attempts.append(f"  -> {what}: it gave {o}")
        return await self._react(run, node, card, args, branch, ctx, o, d, last=f"{what}, which gave: {o}")


    async def _patch(self: Executor, run: Run, failed: PlanNode, branch: str | None, ctx: dict[str, Any],
                     raw_nodes: list[dict[str, Any]]) -> tuple[bool, str]:
        async with run.plan_lock:      # the same turn-taking as any other change to the plan
            return await self._splice(run, failed, branch, ctx, raw_nodes)


    async def _splice(self: Executor, run: Run, failed: PlanNode, branch: str | None, ctx: dict[str, Any],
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
                         branch=branch, item_ctx=ctx, origin="repair")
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
                card = await run.c.router.resolve_capability(n.capability, n.intent, within=_menu(run))
                n.tool = card.name if card else None
        errors = [e for e in validate(trial, run.principal, run.c.tools, run.c.policy)
                  if any(e.startswith(v) for v in id_map.values())]
        if errors:
            return False, "; ".join(errors)
        run.plan = trial
        run.plan_version += 1
        for n in new_nodes:
            run.state[n.id] = "pending"
        run.event("patched", node=failed.id, branch=branch, added=[n.id for n in new_nodes])
        return True, ""

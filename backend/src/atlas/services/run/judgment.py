# mypy: disable-error-code="misc"
"""Steps the model does itself (judgment): reading earlier results, looking things up, and reshaping or drafting edits.

Part of the Executor (engine.py): a mixin whose methods run on the Executor itself."""
from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any

from atlas.domain.dataflow import returns_schema, settle_loops
from atlas.domain.guardrails.output_guard import clean_text, fit, for_model
from atlas.domain.models import NodeType, PlanNode, Risk, ToolCard
from atlas.domain.refs import refs_in, resolve
from atlas.domain.validate import validate
from atlas.infra.llm.base import LLMError, dumps
from atlas.infra.llm.outputs import JudgmentOut, PlanOut, room, structured
from atlas.infra.llm.prompts import (
    JUDGMENT_SCHEMA,
    JUDGMENT_SYSTEM,
    PLAN_SCHEMA,
    PLANNER_SYSTEM,
)
from atlas.services.reactive import output_problem
from atlas.services.run.helpers import (
    _as_node,
    _fresh,
    _join_menu,
    _menu,
    _merge,
    _readers,
    _renamed,
    _safe_question,
    _shape,
    _starts_with_step,
    _step_key,
    _tools_block,
    _view,
)
from atlas.services.run.limits import (
    BIG_WINDOW,
    MAX_CHECKS_PER_STEP,
    MAX_LOOKUPS,
    MAX_RESHAPES,
    REACH,
)
from atlas.services.run.state import Pending, Run, _Pause

if TYPE_CHECKING:
    from atlas.services.run.engine import Executor


class Judgment:
    # ================================================================ judgment / approval
    async def _judgment(self: Executor, run: Run, node: PlanNode, scope: dict[str, Any], branch: str | None,
                        ctx: dict[str, Any] | None) -> tuple[str, Any, str]:
        """A reasoning step. Its 'result' is data for later steps; its 'next' can skip later steps, change the rest of
        the plan (with the steps to change, when it has room to be shown the tools), ask the user (whose answer it then
        reasons with), or look a fact up with a read-only tool of this run and decide again."""
        if why := self._spent(run):
            raise LLMError(why)
        key = _step_key(node, branch)
        answer = run.answers.pop(key, None)
        fix = run.fixes.get(key)
        if fix and fix.get("lookup") and (pending := run.c.tools.get(fix["tool"])):   # back from an approval
            await self._looked_up(run, node, branch, ctx, pending, dict(fix.get("args") or {}))
        later = sorted(i for i in run.plan.descendants(node.id) if run.state.get(i) == "pending")
        # why an input is missing (skipped, set aside, declined): so it isn't guessed at ("the file doesn't exist")
        about = [clean_text(n, 300) for n in run.notes if n.split(":", 1)[0].split(" ", 1)[0] in node.deps]
        given = resolve(node.args, scope)
        cap = room(run.c.llm, JUDGMENT_SYSTEM, json.dumps(JUDGMENT_SCHEMA))     # what the prompt may hold besides its rules
        # A model with a big window is shown the tools the way the planner saw them, so it can write the change to the
        # plan itself; one with a small window isn't (it says why, and the planner's prompt writes the steps).
        tools = (_tools_block(run, set(_menu(run) or ()), [n.tool for n in run.plan.nodes if n.tool], cap * 2 // 10)
                 if cap >= BIG_WINDOW and branch is None else "")
        while True:
            whole, seen = _view(run, node.id, cap * 3 // 10)    # every result, its own inputs first; answers; notes
            looked = run.lookups.get(key, [])
            readers = _readers(run) if len(looked) < MAX_LOOKUPS else []
            head = (f"Goal: {run.plan.goal}\nStep: {node.intent or node.capability}\n"
                    + (f"How to judge: {node.criteria}\n" if node.criteria else "")
                    + (f"Ask the user when: {node.ask_if}\n" if node.ask_if else "")
                    + (f"About its inputs: {' | '.join(about)}\n" if about else "")
                    + (f"Fields to work out in 'result' (name:type): {', '.join(node.returns)}\n" if node.returns else "")
                    + f"Later steps: {', '.join(later) or 'none'}\n"
                    + (f"The user answered your question: {clean_text(answer, 300)}\n" if answer else "")
                    + ("Look-up tools (read-only):\n" + "\n".join(readers) + "\n" if readers else "")
                    + ("Tools you can use if the plan has to change:\n" + tools + "\n" if tools else "")
                    + f"Known facts: {dumps(run.memory)}\n\nThe whole run:\n{whole}\nInputs (this step's first):\n")
            data = [for_model("step arguments", given),
                    *(for_model(f"look-up {i + 1}: {x['tool']} {dumps(x['args'])}", x["result"])
                      for i, x in enumerate(looked)), *seen]
            user = head + "\n".join(fit(data, room(run.c.llm, JUDGMENT_SYSTEM, head, json.dumps(JUDGMENT_SCHEMA))))
            run.llm_calls += 1
            out, calls = await structured(run.c.llm, JudgmentOut, purpose=f"judgment:{node.id}",
                                          system=JUDGMENT_SYSTEM, user=user, schema=JUDGMENT_SCHEMA, small=True)
            run.llm_calls += calls - 1
            if out.next != "look_up" or not readers or self._spent(run):
                break
            await self._lookup(run, node, branch, ctx, out.look_up or {})

        result = out.data()
        problem = output_problem(result, returns_schema(node), strict=True)
        if problem and not self._spent(run):
            out, calls = await structured(run.c.llm, JudgmentOut, purpose=f"judgment:{node.id}", system=JUDGMENT_SYSTEM,
                                          user=f"{user}\n\nYour 'result' didn't have what this step declared "
                                               f"({problem}). Answer again, fixing that.",
                                          schema=JUDGMENT_SCHEMA, small=True)
            run.llm_calls += calls
            result = out.data()
        run.event("judgment", node=node.id, output=out.model_dump())
        if out.next == "ask" and not answer and run.checks.get(key, 0) < MAX_CHECKS_PER_STEP:
            run.checks[key] = run.checks.get(key, 0) + 1
            raise _Pause(Pending("question", node.id, {"branch": branch, "ctx": ctx or {}, "then": "checkpoint",
                                                       **_safe_question(node, out.question or out.reason, out.options)}))
        if branch is None and out.next == "skip":
            for sid in set(out.skip) & set(later) - run.active:
                run.state[sid], run.outputs[sid] = "skipped", None
                run.notes.append(f"{sid}: skipped, {out.reason or 'no longer needed'}")
                run.event("node_skipped", node=sid, by=node.id)
        elif branch is None and out.next == "replan":
            ok, why, _ = await self._reshape(run, node, out.reason, nodes=out.nodes, edits=out.edits, self_ok=False)
            if not ok:
                run.notes.append(f"{node.id}: the rest of the plan may not fit, but it couldn't be changed ({why})")
        return "ok", result, ""


    async def _lookup(self: Executor, run: Run, node: PlanNode, branch: str | None, ctx: dict[str, Any] | None,
                      want: dict[str, Any]) -> None:
        """What a reasoning step asked to look up: only a read-only tool of this run. Anything else is recorded as not
        available, so it decides with what it has."""
        name = str(want.get("tool") or "").strip()
        raw = want.get("args")
        args: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
        menu = _menu(run)
        card = run.c.tools.get(name)
        if card is None and run.c.router is not None:
            card = await run.c.router.resolve_capability(name, within=menu)
        if card is None or (menu is not None and card.name not in menu) or card.risk is not Risk.READ:
            run.lookups.setdefault(_step_key(node, branch), []).append(
                {"tool": clean_text(name, 80), "args": args, "ok": False,
                 "result": "not available: look-ups can only use the read-only tools listed"})
            return
        await self._looked_up(run, node, branch, ctx, card, args)


    async def _looked_up(self: Executor, run: Run, node: PlanNode, branch: str | None, ctx: dict[str, Any] | None,
                         card: ToolCard, args: dict[str, Any]) -> None:
        """Run a look-up through the usual gate. Its arguments were written after reading tool output, so they count as
        outside data; it's kept until it has run, so an approval in between runs this call."""
        key = _step_key(node, branch)
        if key not in run.rewritten:
            run.rewritten.append(key)
        run.fixes[key] = {"tool": card.name, "args": args, "lookup": True}
        o, d = await self._invoke(run, node, card, args, branch, ctx)
        run.fixes.pop(key, None)
        run.lookups.setdefault(key, []).append({"tool": card.name, "args": args, "ok": o == "ok",
                                                "result": d if o == "ok" else f"{o}: {clean_text(str(d), 300)}"})
        run.event("looked_up", node=node.id, branch=branch, tool=card.name, ok=o == "ok")


    async def _reach(self: Executor, run: Run, hint: str) -> set[str]:
        """The tools a change to the plan may use: the run's own, plus the registry's best few for what's needed now.
        Any step that reaches a new app or does something riskier gets an approval in front of it (_wider)."""
        reach = set(_menu(run) or ())
        router = run.c.router
        if router is not None:
            try:
                found = await router.search(f"{run.plan.request or run.plan.goal}. {hint}", k=REACH)
            except Exception:          # search is a help here, never a reason to fail
                found = []
            reach |= {c.name for c in found if router.offerable(c)}
        return reach


    async def _reshape(self: Executor, run: Run, at: PlanNode, reason: str, *, nodes: list[dict[str, Any]] | None = None,
                       edits: list[dict[str, Any]] | None = None, self_ok: bool = True) -> tuple[bool, str, bool]:
        """Change the part of the plan that hasn't run: a whole new set of steps for the rest (`nodes`, or written by
        the planner's own prompt when there are none), or targeted `edits` (add, replace, remove, set_args). Done work
        stays done and new steps can use its results. The changed plan is checked like a new one; a plan shape already
        tried is refused; new apps or more risk get an approval first. Returns (ok, why not, whether `at` itself was
        changed). Parallel steps can each want a change: they take turns, each on the plan as it is by then."""
        if run.replans >= MAX_RESHAPES:
            return False, f"the plan has already changed {MAX_RESHAPES} times", False
        reach = await self._reach(run, reason)
        seen = run.plan_version
        written_here = edits is None and nodes is None
        if written_here:
            drafted = await self._draft(run, at, reason, reach)
            if isinstance(drafted, str):
                return False, drafted, False
            nodes = drafted
        async with run.plan_lock:
            if written_here and run.plan_version != seen:    # steps written for a plan that has since changed
                return False, "the plan changed while these steps were being written: look at it as it is now", False
            return await self._apply(run, at, reason, nodes, edits, reach, self_ok)


    async def _apply(self: Executor, run: Run, at: PlanNode, reason: str, nodes: list[dict[str, Any]] | None,
                     edits: list[dict[str, Any]] | None, reach: set[str], self_ok: bool) -> tuple[bool, str, bool]:
        before = _shape(run, run.plan.nodes)
        if before not in run.shapes:
            run.shapes.append(before)
        run.replans += 1
        prefix = f"r{run.replans}_"            # ids go inside ${...}, where a dot would end the name
        if edits is not None:
            built = self._edited(run, at, edits, prefix, self_ok)
            if isinstance(built, str):
                return False, built, False
            trial_nodes, fresh, touched = built
        else:
            keep = [n for n in run.plan.nodes if run.state.get(n.id) != "pending" or n.id in run.active]
            raw = [_as_node(n) for n in nodes or [] if n.get("id")]
            names = {n["id"]: prefix + str(n["id"]) for n in raw}
            fresh = [_fresh(n, names, names[n["id"]]) for n in raw]
            trial_nodes, touched = keep + fresh, False
        if not fresh and edits is None:
            return False, "no steps", False
        ids = {n.id for n in trial_nodes}
        for n in fresh:
            n.deps = [d for d in dict.fromkeys(n.deps + sorted((refs_in([n.args, n.foreach]) & ids) - {n.id}))
                      if d in ids]
            if n.type is NodeType.TOOL and not n.tool:
                card = await run.c.router.resolve_capability(n.capability, n.intent, within=reach)
                n.tool = card.name if card and run.c.router.offerable(card) else None
        for n in trial_nodes:          # a removed step is no longer waited for
            n.deps = [d for d in n.deps if d in ids]
        gate = self._wider(run, fresh, prefix, reason)
        trial = run.plan.model_copy(update={"nodes": ([gate] if gate else []) + trial_nodes})
        settle_loops(trial, run.c.tools)
        open_ids = {n.id for n in trial.nodes if run.state.get(n.id, "pending") == "pending"}
        errors = [e for e in validate(trial, run.principal, run.c.tools, run.c.policy) if _starts_with_step(e, open_ids)]
        if errors:
            return False, "; ".join(errors[:6]), False
        # The steps this changes were checked as not started before the waits above (binding a tool takes one). Check
        # again now: from here to the swap nothing waits, and a step's claim doesn't either, so a step either began
        # before this (the change is refused) or begins after it (and starts again from the changed plan).
        was = {n.id for n in run.plan.nodes}
        started = sorted(((({n.id for n in fresh} & was) | (was - ids)) - {at.id}) & run.begun)
        if started:
            return False, f"{', '.join(started)} started while this change was being worked out", False
        if _shape(run, trial.nodes) in run.shapes:
            return False, "that brings back a plan that was already tried", False
        run.shapes.append(_shape(run, trial.nodes))
        dropped = [i for i in run.state if i not in ids and run.state[i] == "pending"]
        for d in dropped:
            run.state.pop(d, None)
        run.plan = trial
        run.plan_version += 1
        _join_menu(run, [n.tool for n in fresh if n.tool])
        for n in trial.nodes:
            run.state.setdefault(n.id, "pending")
        run.notes.append(f"The plan changed: {reason}")
        run.event("replanned", at=at.id, reason=reason, dropped=dropped, added=[n.id for n in fresh],
                  how="edits" if edits is not None else "new steps")
        return True, "", touched


    def _edited(self: Executor, run: Run, at: PlanNode, edits: list[dict[str, Any]], prefix: str,
                self_ok: bool = True) -> tuple[list[PlanNode], list[PlanNode], bool] | str:
        """The plan with `edits` applied, the steps they wrote, and whether `at` was one of them; or why not. Only
        steps that haven't started can change, and the step being rethought (it starts over, unless it's a reasoning
        step that is deciding right now: `self_ok` is False); never an approval."""
        nodes = copy.deepcopy(run.plan.nodes)
        index = {n.id: i for i, n in enumerate(nodes)}

        def editable(i: str) -> str:
            if i not in index:
                return f"there's no step {i!r}"
            if nodes[index[i]].type is NodeType.APPROVAL:
                return f"{i} is an approval: those are Atlas's, not the plan's"
            if i == at.id and not self_ok:
                return f"{i} is deciding right now, so its own work can't be changed from inside it"
            if i != at.id and (run.state.get(i) != "pending" or i in run.begun):
                return f"{i} has already started or finished"
            return ""

        adds = [e for e in edits if e.get("op") == "add" and isinstance(e.get("step"), dict) and e["step"].get("id")]
        names = {str(e["step"]["id"]): prefix + str(e["step"]["id"]) for e in adds}
        written: dict[str, PlanNode] = {}
        removed: set[str] = set()
        for e in edits:
            op, target = e.get("op"), str(e.get("id") or "")
            if op == "add" and e in adds:
                n = _fresh(_as_node(e["step"]), names, names[str(e["step"]["id"])])
                nodes.append(n)
                written[n.id] = n
                continue
            if op not in ("replace", "remove", "set_args"):
                return f"unknown edit {op!r}: use add, replace, remove or set_args"
            if why := editable(target):
                return why
            if op == "remove":
                removed.add(target)
            elif op == "replace" and isinstance(e.get("step"), dict):
                n = _fresh(_as_node({**e["step"], "id": target}), names, target)
                nodes[index[target]] = n
                written[target] = n
            elif op == "set_args" and isinstance(e.get("args"), dict):
                n = nodes[index[target]]
                n.args, n.origin = _merge(n.args, _renamed(e["args"], names)), "replan"
                written[target] = n
            else:
                return f"edit {op} of {target} needs {'step' if op == 'replace' else 'args'}"
        nodes = [n for n in nodes if n.id not in removed]
        touched = at.id in written or at.id in removed
        return nodes, list(written.values()), touched


    async def _draft(self: Executor, run: Run, at: PlanNode, reason: str, reach: set[str]) -> list[dict[str, Any]] | str:
        """New steps for the rest of the request, for when whoever asked for a change didn't write them: the planner's
        own prompt and format (the one tuned against the planning eval), with the run so far added to it. Only its
        `nodes` are used; what it says the user wants stays as the original plan had it."""
        if why := self._spent(run):
            return why
        run.llm_calls += 1
        cap = room(run.c.llm, PLANNER_SYSTEM, json.dumps(PLAN_SCHEMA))
        head, view = _view(run, at.id, cap * 3 // 10)
        tools = _tools_block(run, reach, [n.tool for n in run.plan.nodes if n.tool], cap * 3 // 10)
        intro = (f"{head}\nThis request is partly done, and the plan has to change: {clean_text(reason, 300)}\n"
                 "Plan only the steps still needed. The steps that are done are listed above, with their results "
                 "below: use them as ${step_id.field}; don't repeat them, or anything under 'Already tried'.\n\n"
                 f"Capability menu:\n{tools}\n\nWhat came back so far:\n")
        try:
            seen = "\n".join(fit(view, room(run.c.llm, PLANNER_SYSTEM, intro, json.dumps(PLAN_SCHEMA))))
            out, calls = await structured(run.c.llm, PlanOut, purpose=f"replan:{at.id}", system=PLANNER_SYSTEM,
                                          user=intro + (seen or "nothing"), schema=PLAN_SCHEMA)
        except LLMError as e:
            return str(e)
        run.llm_calls += calls - 1
        if not out.nodes:
            return clean_text(out.out_of_scope, 200) or "it wrote no steps"
        return out.nodes


    @staticmethod
    def _wider(run: Run, fresh: list[PlanNode], prefix: str, reason: str) -> PlanNode | None:
        """A change that makes changes in an app the plan didn't touch, or does something riskier, isn't just a fix: the
        user agrees first. The approval is added by code, before the steps that go further. A read can't change
        anything, and one that would carry data elsewhere is asked about when it runs (_outbound)."""
        order = list(Risk)
        old = [c for c in (run.c.tools.get(n.tool or "") for n in run.plan.nodes) if c]
        apps, top = {c.app for c in old}, max((order.index(c.risk) for c in old), default=0)
        cards = {n.id: run.c.tools.get(n.tool or "") for n in fresh}
        wider = [n for n in fresh if (c := cards[n.id]) and c.risk is not Risk.READ
                 and (c.app not in apps or order.index(c.risk) > top)]
        if not wider:
            return None
        gate = PlanNode(id=f"{prefix}ok", type=NodeType.APPROVAL,
                        intent=f"The plan changed ({clean_text(reason, 200)}). It now also needs: "
                               + ", ".join(dict.fromkeys(cards[n.id].name.replace("__", " · ") for n in wider))  # type: ignore[union-attr]
                               + ". Go ahead?")
        for n in wider:
            n.deps.append(gate.id)
        return gate

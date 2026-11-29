"""Small pure functions the executor's parts share: reading results, building menus and previews, keys and
fingerprints. No state, no I/O."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

from atlas.domain.guardrails.output_guard import LEFT_OUT, clean_text, for_model
from atlas.domain.guardrails.patterns import redact
from atlas.domain.models import NodeType, Plan, PlanNode, Risk, SagaType, ToolCard
from atlas.domain.policy import _flatten_strings
from atlas.domain.refs import REF, RefError, no_loop, refs_in, resolve
from atlas.domain.validate import ancestors
from atlas.infra.llm.base import dumps
from atlas.services.menu import labels, render
from atlas.services.reactive import ALLOWED_ACTIONS
from atlas.services.run.limits import (
    DONE_STATES,
    MAX_AUDIT_CHARS,
)
from atlas.services.run.state import Pending, Run


def _stamp(node: PlanNode) -> str:
    """What a step does, as one string: if it differs between two moments, the step was edited in between."""
    return dumps({"type": node.type.value, "tool": node.tool, "args": node.args, "foreach": node.foreach,
                  "origin": node.origin})


def _offered(branch: str | None) -> list[str]:
    """What a rethink may do for this step. One item of a loop can't replan the whole plan; it can rewrite its own
    step (if code finds nothing has worked yet) or fix just its own work."""
    return list(ALLOWED_ACTIONS) if branch is None else [a for a in ALLOWED_ACTIONS if a != "replan"]


def _own_edits(edits: list[dict[str, Any]] | None, step: str) -> bool:
    """Edits that only rewrite the step itself (its arguments or the step), nothing else."""
    return bool(edits) and all(e.get("op") in ("set_args", "replace") and e.get("id") == step for e in edits or [])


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
    return any(v.strip() and v.casefold() not in said for v in _values(args) if not refs_in(v))


def _values(value: Any) -> list[str]:
    """Every text and number in the arguments: an amount or an account number from an email counts as much as text."""
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [str(value)]
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [x for v in value.values() for x in _values(v)]
    if isinstance(value, list):
        return [x for v in value for x in _values(v)]
    return []


def _for_audit(value: Any) -> Any:
    text = redact(json.dumps(value, default=str))
    return text if len(text) <= MAX_AUDIT_CHARS else text[:MAX_AUDIT_CHARS] + " …"


def _one_pause(pauses: list[Pending]) -> Pending:
    """Several steps stopped in one wave. A question or a sign-in goes first, on its own; calls waiting for approval
    become one approval with a yes or no for each."""
    others = [p for p in pauses if not (p.kind == "approval" and p.payload.get("step"))]
    if others or len(pauses) == 1:
        return (others or pauses)[0]
    calls = [c for p in pauses for c in p.payload.get("calls") or []]
    first = pauses[0]
    return Pending("approval", first.node, {**first.payload, "calls": calls, "message": f"Allow these {len(calls)} actions?"})


def _calls(payload: dict[str, Any], node: str) -> list[dict[str, Any]]:
    """The calls an approval covers (approvals saved before batching named one call at the top level)."""
    if payload.get("calls"):
        return list(payload["calls"])
    return [{"key": f"step:{node}" + (f"#{payload['branch']}" if payload.get("branch") else ""), "node": node,
             "branch": payload.get("branch"), "ctx": payload.get("ctx", {}), "tool": payload["tool"], "args": payload["args"]}]


def _candidates(args: dict[str, Any], scope: dict[str, Any], run: Run | None = None) -> list[Any] | None:
    """Several items where a step takes the first one (${find.matches[0].path} with three matches): the first may not
    be the one meant, so a checkpoint looks at them. None when nothing is ambiguous, including when the tool that
    produced them ranks its results and the first is clearly ahead (or it ranks without saying by how much)."""
    for text in _flatten_strings(args):
        for m in REF.finditer(text):
            path = m.group(2)
            if "[0]" not in path:
                continue
            try:
                items = resolve("${" + m.group(1) + path[:path.index("[0]")] + "}", scope)
            except RefError:
                continue
            if not isinstance(items, list) or len(items) < 2:
                continue
            if run is not None and _clear_winner(run, m.group(1), items):
                continue
            return items[:10]
    return None


def _clear_winner(run: Run, step: str, items: list[Any]) -> bool:
    try:
        card = run.c.tools.get(run.plan.node(step).tool or "")
    except KeyError:
        return False
    if card is None or not card.binding.ranked:
        return False
    first, second = (x.get("score") if isinstance(x, dict) else None for x in items[:2])
    if not isinstance(first, (int, float)) or not isinstance(second, (int, float)):
        return True                    # ranked, without scores: its order is the answer
    return first > second


def _readers(run: Run) -> list[str]:
    """The read-only tools of this run, as a reasoning step's look-up menu (how each is called)."""
    cards = [c for c in (run.c.tools.get(n) for n in sorted(_menu(run) or ())) if c and c.risk is Risk.READ]
    return render(cards[:10])


def _view(run: Run, focus: str, budget: int | None = None) -> tuple[str, list[str]]:
    """The whole run, for any step that has to think about it (a rethink, a reasoning step, a new plan): plain facts
    written by Atlas, then everything that came from tools, fenced. Results nearest the step come first, so when the
    model can't read it all, what's cut is what matters least. The plain part is kept within `budget` characters, by
    showing fewer notes and tries and folding finished steps into a count, so it can't crowd out the data or push a
    small model's prompt past what it can read."""
    plan = run.plan
    near = ancestors(plan, focus) if any(n.id == focus for n in plan.nodes) else set()

    def line(n: PlanNode) -> str:
        what = n.tool or n.capability or n.intent or n.type.value
        extra = (f" for each of {n.foreach}" if n.foreach else "") + (f" after {', '.join(n.deps)}" if n.deps else "")
        return (f"- {n.id} [{n.type.value}] {what}: {run.state.get(n.id, 'removed')}{extra}"
                + (" (added while running)" if n.origin != "plan" else "") + ("  <- here" if n.id == focus else ""))

    needs = [f"- {x.get('outcome')} ({x.get('tool')})" for x in plan.needs if isinstance(x, dict)]

    def build(notes: int, tries: int, said: int, fold: bool) -> str:
        shown = [n for n in plan.nodes if not fold or n.id == focus or n.id in near
                 or run.state.get(n.id) not in DONE_STATES]
        steps = [line(n) for n in shown]
        if len(shown) < len(plan.nodes):
            steps.append(f"- ({len(plan.nodes) - len(shown)} other steps are already done or skipped)")
        return (f"Request: {clean_text(plan.request or plan.goal, 600 if not fold else 300)}\nGoal: {plan.goal}\n"
                + ("Results wanted:\n" + "\n".join(needs) + "\n" if needs else "")
                + ("The user said in this run:\n" + "\n".join(f"- asked \"{clean_text(s['question'], 200)}\": "
                                                              f"{clean_text(s['answer'], 300)}" for s in run.said[-said:])
                   + "\n" if run.said else "")
                + "Steps (state):\n" + "\n".join(steps) + "\n"
                + ("Notes:\n" + "\n".join(f"- {clean_text(x, 300)}" for x in run.notes[-notes:]) + "\n" if run.notes else "")
                + ("Already tried (don't repeat these):\n" + "\n".join(f"- {clean_text(x, 300)}"
                                                                      for x in run.attempts[-tries:]) + "\n"
                   if run.attempts else ""))

    head = ""
    for level in ((20, 20, 10, False), (10, 10, 6, False), (6, 6, 4, True), (3, 3, 2, True)):
        head = build(*level)
        if budget is None or len(head) <= budget:
            break
    else:                              # still too long: keep both ends (what was asked, and what was just tried)
        head = head[: budget // 2] + "\n… (cut to fit)\n" + head[-(budget // 2):] if budget else head
    waiting = {n.id: n.args for n in plan.nodes if run.state.get(n.id) == "pending" and n.args}
    order = sorted((n for n in plan.nodes if run.outputs.get(n.id) is not None and n.type is not NodeType.APPROVAL),
                   key=lambda n: (n.id not in near, -plan.nodes.index(n)))
    data = ([for_model("arguments of the steps not run yet", waiting)] if waiting else []) + [
        for_model(f"result of {n.id}", run.outputs.get(n.id)) for n in order]
    return head, data


def _tools_block(run: Run, reach: set[str], first: list[str | None], limit: int) -> str:
    """The tools a change to the plan can use, written the way the planner saw its menu (names, what, arguments,
    what each returns), so a step written now has the right arguments. The tools the plan already uses come first;
    when there isn't room for all, whole entries are left out, never cut."""
    names = [n for n in dict.fromkeys([*(f for f in first if f), *sorted(reach)])]
    out: list[str] = []
    used = 0
    for text in render([c for c in (run.c.tools.get(n) for n in names) if c]):
        if out and used + len(text) > limit:
            break
        out.append(text)
        used += len(text)
    return "\n".join(out)


def _upstream_done(run: Run, node: PlanNode) -> int:
    """How many tool steps this one waits on (directly or not) are done: when it grows, the step is getting somewhere
    even if it hasn't succeeded itself."""
    return sum(1 for i in ancestors(run.plan, node.id)
               if run.state.get(i) == "done" and run.plan.node(i).type is NodeType.TOOL)


_NEW_ID = re.compile(r"\b[re]\d+_")


def _shape(run: Run, nodes: list[PlanNode]) -> str:
    """What the not-yet-run part of a plan does, without the ids rewrites give their steps: a plan that comes back to
    a shape it had before is going in circles."""
    rows = sorted(_NEW_ID.sub("", json.dumps([n.type.value, n.tool or n.capability, n.args, n.foreach], sort_keys=True,
                                             default=str))
                  for n in nodes if run.state.get(n.id, "pending") == "pending" and n.type is not NodeType.APPROVAL)
    return _fingerprint("shape", {"rows": rows})


def _starts_with_step(error: str, ids: set[str]) -> bool:
    return any(error.startswith(i) and not error[len(i):len(i) + 1].isalnum() and error[len(i):len(i) + 1] != "_"
               for i in ids)


def _words(run: Run, tool: str | None) -> str:
    """A tool as the person would say it ("create a folder"), never its internal name. The full record, with names and
    every result as the tool gave it, stays in the run for the model's context and the trace."""
    card = run.c.tools.get(tool or "")
    return labels(card)[0] if card else (tool or "a step").split("__", 1)[-1].replace("_", " ")


def _counted(run: Run, tools: list[str]) -> str:
    said: dict[str, int] = {}
    for t in tools:
        said[_words(run, t)] = said.get(_words(run, t), 0) + 1
    return ", ".join(w if n == 1 else f"{w} ({n} times)" for w, n in said.items())


def _trouble(run: Run) -> str:
    """What code knows went wrong, in plain words: a tool that never worked in this run. A call that failed and then
    worked (a retry, a fixed path) is the run doing its job, so it isn't reported. A model's reply can say more than
    happened; this can't. The whole record (every call, its arguments and result) stays in the run and the trace."""
    worked: dict[str, bool] = {}
    for c in run.calls:
        w = _words(run, str(c.get("tool", "")))
        worked[w] = worked.get(w, False) or bool(c.get("ok"))
    failed = [w for w, ok in worked.items() if not ok]
    return ("Couldn't complete: " + ", ".join(failed) + ".") if failed else ""


def _join_menu(run: Run, names: list[str]) -> None:
    """Tools a change brought in become the run's own: later changes can use them too."""
    run.plan.menu = list(dict.fromkeys([*run.plan.menu, *names]))


def _fresh(raw: dict[str, Any], names: dict[str, str], new_id: str) -> PlanNode:
    """A step written while the plan runs, with the ids of other new steps renamed to match."""
    return PlanNode(**{**raw, "id": new_id, "deps": [names.get(d, d) for d in raw.get("deps") or []],
                       "args": _renamed(raw.get("args") or {}, names), "origin": "replan",
                       "foreach": _renamed(raw["foreach"], names) if raw.get("foreach") else None})


def _menu(run: Run) -> set[str] | None:
    """The tools this run may reach for when it changes its own plan: what the planner had, or failing that what the
    plan uses. None only for very old runs, which keep the old behaviour."""
    names = set(run.plan.menu) | {n.tool for n in run.plan.nodes if n.tool}
    return names or None


def _safe_question(node: PlanNode, question: str, options: list[str]) -> dict[str, Any]:
    """A question written by a model that read tool output. It goes to the user, so it's cleaned like anything else
    from outside: one that reads as instructions (or asks for a password) is replaced, and so are its options."""
    text = clean_text(question, 300)
    if text == LEFT_OUT or not text.strip():
        text = f"I'm stuck on \"{node.intent or node.capability or node.id}\". How should I continue?"
    picks = [o for o in (clean_text(x, 100) for x in options) if o != LEFT_OUT][:8]
    return {"question": text, "options": picks}


def _with_pick(args: dict[str, Any], index: int | None) -> dict[str, Any]:
    if index is None:
        return args
    return _map_strings(args, lambda s: REF.sub(lambda m: "${" + m.group(1) + m.group(2).replace("[0]", f"[{index}]", 1)
                                                + "}", s))


def _renamed(value: Any, names: dict[str, str]) -> Any:
    return _map_strings(value, lambda s: REF.sub(lambda m: "${" + names.get(m.group(1), m.group(1)) + m.group(2) + "}", s))


def _map_strings(value: Any, fn: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, dict):
        return {k: _map_strings(v, fn) for k, v in value.items()}
    if isinstance(value, list):
        return [_map_strings(v, fn) for v in value]
    return value


def _as_node(raw: dict[str, Any]) -> dict[str, Any]:
    """A model-written step, made readable: known fields only, one capability name, and only tool or judgment."""
    keep: dict[str, Any] = {k: raw[k] for k in ("id", "type", "capability", "intent", "args", "deps", "foreach", "returns")
                            if k in raw}
    keep["id"] = str(keep["id"])
    for brief in ("criteria", "ask_if"):
        if raw.get(brief) is not None and not no_loop(str(raw[brief])):
            keep[brief] = str(raw[brief])[:300]
    if no_loop(keep.get("foreach")):
        keep["foreach"] = None
    if keep.get("type") not in ("tool", "judgment"):
        keep["type"] = "tool"
    if isinstance(keep.get("capability"), str) and "|" in keep["capability"]:
        keep["capability"] = keep["capability"].split("|")[0].strip()
    return keep


def _repeatable(card: ToolCard) -> bool:
    """Running this twice does no harm, so a retry or a crash needs no thought."""
    b = card.binding
    return card.risk is Risk.READ or b.idempotent or b.saga.type is SagaType.RETRIABLE


def _key(node_id: str, branch: str | None) -> str:
    return f"step:{node_id}" + (f"#{branch}" if branch else "")


def _step_key(node: PlanNode, branch: str | None) -> str:
    return _key(node.id, branch)


def _fingerprint(tool: str, args: dict[str, Any]) -> str:
    """An approval covers one tool with these arguments; anything else asks again."""
    return hashlib.sha256(json.dumps([tool, args], sort_keys=True, default=str).encode()).hexdigest()

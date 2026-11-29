# mypy: disable-error-code="misc"
"""Ending a run: its outcomes, the reply, the summary, and what it may still write.

Part of the Executor (engine.py): a mixin whose methods run on the Executor itself."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from atlas.domain.guardrails.output_guard import clean_text, fit, for_model
from atlas.domain.guardrails.patterns import redact
from atlas.domain.models import NodeType, Risk
from atlas.domain.refs import RefError, resolve
from atlas.infra.llm.base import LLMError, dumps
from atlas.infra.llm.outputs import AnswerOut, room, structured
from atlas.infra.llm.prompts import (
    ANSWER_SCHEMA,
    ANSWER_SYSTEM,
)
from atlas.services.run.helpers import (
    _counted,
    _trouble,
    _words,
)
from atlas.services.run.limits import (
    MAX_ANSWER_CHARS,
)
from atlas.services.run.state import Run

if TYPE_CHECKING:
    from atlas.services.run.engine import Executor


class Finishing:
    # ================================================================ helpers
    def _scope(self: Executor, run: Run, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
        scope = dict(run.outputs)
        if ctx is not None:
            # `${item.path}` reads the element's own field (what the planner is told to write); `${item.root.path}` and
            # `${item.root}` still work, and the loop's own keys win over a field of the same name
            root = ctx.get("root")
            scope["item"] = {**root, **ctx} if isinstance(root, dict) else ctx
        return scope


    def _written(self: Executor, run: Run, ctx: dict[str, Any] | None, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """Arguments a repair wrote, with their `${…}` filled in from this step's own scope. A reference that can't be
        filled in never reaches a tool as text: the model is told, and decides again."""
        try:
            given = resolve(args, self._scope(run, ctx))
        except RefError as e:
            return {}, f"{e}. Write the actual value, or a reference to a result that exists at this step"
        if "${" in dumps(given):
            return {}, "an argument still has a ${…} in it that isn't a reference to anything. Write the actual value"
        return given, ""


    async def _finish(self: Executor, run: Run) -> Run:
        """Every step is finished or skipped. What counts is the last step of each outcome, the one no other tool
        step builds on: a find that worked doesn't make "open the file" done when the open was skipped. If none of
        those ran and the user didn't choose that, calling the run "done" would mislead."""
        met, missed = self._outcomes(run)
        said = " ".join(n for n in run.notes if n.startswith("Not done"))
        for outcome in missed:
            if outcome not in said:            # the plan already said it (no tool can do it): once is enough
                run.notes.append(f"Not done: {outcome}")
        if met is None:                # a plan without needs: judge by the last step of each line of work
            tools = [n for n in run.plan.nodes if n.type is NodeType.TOOL]
            last = [n for n in tools if not any(run.plan.node(d).type is NodeType.TOOL for d in run.plan.descendants(n.id))]
            met = ["the request"] if not tools or any(run.state.get(n.id) == "done" for n in last) else []
        answer = self._quick(run, met, missed) or await self._answer(run)
        digest = False
        if not answer and met:         # the model couldn't write it up: what came back is shown as it came
            answer, digest = self._digest(run), True
        if not met and not run.declined and (empty := self._found_nothing(run)):
            # it looked and there was nothing there: an answer, not a failure ("no page called that")
            run.notes = [n for n in run.notes if not n.startswith("Not done")] + [
                f"Nothing found: {_counted(run, empty)} came back empty, so there was nothing more to do"]
            run.status = "done"
            run.reply = self._summary(run, answer=answer or "I looked, and found nothing matching that.",
                                      notes=not answer)
            run.event("run_done", status="done", nothing_found=empty, tool_calls=run.tool_calls,
                      llm_calls=run.llm_calls)
            return run
        if not met and not run.declined:
            run.status = "failed"
            run.reply = self._summary(run, answer=answer or "Nothing was done.", notes=not answer)
            run.event("run_failed", reason="no step could be done", llm_calls=run.llm_calls)
            return run
        run.status = "partial" if missed else "done"
        run.reply = self._summary(run, answer=answer, notes=digest)
        run.event("run_done", status=run.status, tool_calls=run.tool_calls, llm_calls=run.llm_calls, missed=missed)
        return run


    @staticmethod
    def _found_nothing(run: Run) -> list[str]:
        """The tools whose empty results are why nothing more was done ("search: no matches"), when that's the whole
        story: no step failed, and every skipped step was waiting on one of those empty results. Anything else (an
        error, a limit, a step turned down) is a real failure and gets [] here."""
        nodes = {n.id: n for n in run.plan.nodes}
        if any(state == "failed" for state in run.state.values()):
            return []
        empty = {i for i, n in nodes.items() if n.type is NodeType.TOOL and run.state.get(i) == "done"
                 and _is_empty(run.outputs.get(i))}
        skipped = [i for i in nodes if run.state.get(i) == "skipped"]
        if not empty or not skipped:
            return []

        def waits_on_empty(node_id: str, seen: set[str]) -> bool:
            for dep in nodes[node_id].deps:
                if dep in empty or (dep not in seen and dep in nodes and waits_on_empty(dep, seen | {dep})):
                    return True
            return False
        if not all(waits_on_empty(i, {i}) for i in skipped):
            return []
        return [nodes[i].tool or i for i in sorted(empty)]

    @staticmethod
    def _outcomes(run: Run) -> tuple[list[str] | None, list[str]]:
        """Which of the outcomes the user asked for came true: each is done when a step of its tool (or a reasoning
        step, for 'judgment') finished. Outcomes nothing could do count as missed. None when the plan has no needs."""
        wanted = [n for n in run.plan.needs if n.get("tool") != "none"]
        missed = [u["need"] for u in run.plan.unsupported]
        if not wanted:
            return None, missed
        met = []
        for need in wanted:
            tool = need["tool"]
            steps = [n for n in run.plan.nodes if run.state.get(n.id) == "done"
                     and (n.tool == tool or (tool == "judgment" and n.type is NodeType.JUDGMENT))]
            if not steps:
                missed.append(need["outcome"])
                continue
            items = [r for n in steps if n.foreach for r in (run.partial.get(n.id) or {}).values()]
            good = [r for r in items if r.get("status") == "ok"]
            if items and len(good) < len(items):          # a step over many items did only some of them
                missed.append(f"{need['outcome']} (done for {len(good)} of {len(items)})")
                if good:
                    met.append(need["outcome"])
            else:
                met.append(need["outcome"])
        return met, missed


    async def _fail(self: Executor, run: Run, reason: str) -> Run:
        """The run stopped part-way. The reason is kept for the record; the user gets plain words."""
        run.status = "failed"
        run.notes.append(f"stopped: {reason}")
        run.event("run_failed", reason=reason)
        answer = await self._answer(run)
        run.reply = self._summary(run, answer=answer or "Something went wrong, so I stopped. Nothing after that point "
                                                        "was done.")
        return run


    def _quick(self: Executor, run: Run, met: list[str] | None, missed: list[str]) -> str:
        """The reply for a run that did what was asked, with nothing to report, so no model call is spent on it: every
        outcome wanted was an action (not a read, whose result is the answer, or a reasoning step), nothing was
        skipped, declined, asked or reworked. "" when the model should write it."""
        if (not self.quick_reply or not met or missed or run.notes or run.said or run.declined or run.attempts
                or any(n.type is NodeType.JUDGMENT for n in run.plan.nodes)):
            return ""
        wanted = [n.get("tool", "") for n in run.plan.needs if n.get("tool") != "none"]
        cards = [run.c.tools.get(t) for t in wanted]
        if not wanted or any(c is None or c.risk is Risk.READ for c in cards):
            return ""
        return f"Done: {run.plan.goal.rstrip('. ')}."


    @staticmethod
    def _digest(run: Run) -> str:
        """The reply when the model couldn't write one: what the last steps gave back, cut and redacted, as it came.
        "" when no step has a result to show."""
        parts: list[str] = []
        for n in reversed(run.plan.nodes):
            if len(parts) == 3:
                break
            if n.type is NodeType.APPROVAL or run.state.get(n.id) != "done" or run.outputs.get(n.id) is None:
                continue
            text = redact(json.dumps(run.outputs[n.id], default=str, ensure_ascii=False))
            parts.append(f"{_words(run, n.tool) if n.tool else n.id}: " + (text if len(text) <= 600 else text[:599] + "…"))
        return ("I couldn't write this up, so here is what came back. " + " | ".join(reversed(parts))) if parts else ""


    async def _answer(self: Executor, run: Run) -> str:
        """What the user asked for, in words, from the results. "" when there's nothing to go on, and the summary
        stands alone."""
        limit = min(MAX_ANSWER_CHARS, room(run.c.llm, ANSWER_SYSTEM, json.dumps(ANSWER_SCHEMA), dumps(run.notes)) - 2000)
        results: list[str] = []
        for n in reversed(run.plan.nodes):     # the latest results first: they're closest to the answer
            if n.type is NodeType.APPROVAL or run.outputs.get(n.id) is None:
                continue
            text = for_model(n.tool or n.id, run.outputs[n.id])
            if sum(map(len, results)) + len(text) > limit:
                results.insert(0, fit([text], max(0, limit - sum(map(len, results))))[0])
                break
            results.insert(0, text)
        if (not results and not run.notes) or run.llm_calls >= self.budget.max_llm_calls:
            return ""
        steps = [f"- {n.capability or n.intent or n.id}: {run.state.get(n.id, 'pending')}"
                 for n in run.plan.nodes if n.type is not NodeType.APPROVAL]
        said = [f"asked \"{clean_text(s['question'], 200)}\": {clean_text(s['answer'], 300)}" for s in run.said]
        user = (f"Request: {run.plan.request or run.plan.goal}\nSteps:\n" + "\n".join(steps) +
                (f"\nThe user said: {dumps(said)}" if said else "") +
                f"\nNotes: {dumps(run.notes)}\n\nResults:\n" + ("\n".join(results) or "(none)"))
        try:
            out, calls = await structured(run.c.llm, AnswerOut, purpose="answer", system=ANSWER_SYSTEM, user=user,
                                          schema=ANSWER_SCHEMA)
        except LLMError as e:
            run.event("answer_failed", error=str(e)[:200])
            return ""
        run.llm_calls += calls
        return out.reply


    def _summary(self: Executor, run: Run, cancelled: bool = False, answer: str = "", notes: bool = False) -> str:
        """The reply: the model's answer (or a plain one), then what code knows: every call that was made and how it
        went, the changes that can be undone, and what wasn't done. `notes` adds all the run's notes even with an answer
        (for when the answer is only the raw results)."""
        undone = [e for e in run.journal.entries if e.status == "compensated"]
        lines = ["Cancelled." if cancelled else answer or "Done."]
        if trouble := _trouble(run):
            lines.append(trouble)
        if undone:
            lines.append("Undone: " + _counted(run, [e.tool for e in undone]) + ".")
        if run.notes and (not answer or notes):    # an answer in the model's words already explains them
            lines.append("Notes: " + " | ".join(run.notes))
        elif answer:                       # except what wasn't done: that's stated by code, whatever the answer says
            lines += [n.rstrip(".") + "." for n in run.notes if n.startswith("Not done")]
        return redact(" ".join(lines))


RESULT_KEYS = {"results", "items", "data", "matches", "hits", "pages", "records", "entries", "files", "messages", "rows",
               "documents", "objects", "values", "list", "found"}


def _is_empty(value: Any) -> bool:
    """A result with nothing in it: nothing at all, empty text or list, or a record whose results are empty
    ({"results": [], "notices": ["No results matched."]}: a note about the search isn't a result). Text holding JSON is
    read first, as tools often answer that way."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return not value.strip()
    if value is None or value == "" or value == [] or value == {}:
        return True
    if not isinstance(value, dict) or any(isinstance(v, dict) and v for v in value.values()):
        return False
    named = [v for k, v in value.items() if k.lower() in RESULT_KEYS and isinstance(v, list)]
    lists = named or [v for v in value.values() if isinstance(v, list)]
    return bool(lists) and all(not v for v in lists)

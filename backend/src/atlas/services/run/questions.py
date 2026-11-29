# mypy: disable-error-code="misc"
"""A tool's question to the person mid-call (MCP elicitation): waiting for a live answer, pausing with it
saved, and the person's answer.

Part of the Executor (engine.py): a mixin whose methods run on the Executor itself."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from atlas.domain.models import PlanNode, Risk, ToolCard
from atlas.services.elicit import MAX_PER_STEP as ELICIT_MAX_PER_STEP
from atlas.services.elicit import answer_for, as_question, question_id
from atlas.services.run.helpers import (
    _step_key,
)
from atlas.services.run.limits import (
    ELICIT_MAX_REPLAYS,
)
from atlas.services.run.state import Pending, Run, RunContext

if TYPE_CHECKING:
    from atlas.services.run.engine import Executor


class Questions:
    async def answer(self: Executor, run: Run, ctx: RunContext, text: str, fields: dict[str, Any] | None = None,
                     decline: bool = False) -> Run:
        """Answer a pending question: the paused item is skipped with the user's note. After a sign-in it runs again.
        A tool's own question (MCP elicitation) is answered for the tool: its step runs again and is given it."""
        run.ctx = ctx
        if not run.pending or run.pending.kind not in ("question", "connect"):
            raise ValueError("run is not waiting for an answer")
        p = run.pending
        if p.kind == "question" and p.payload.get("elicitation"):
            try:
                got = answer_for(p.payload["elicitation"], text, fields, decline)
            except ValueError:         # checked before it got here (AssistantService.command); a no, never a guess
                got = {"action": "decline"}
            run.elicited[f"{p.payload['key']}|{p.payload['qid']}"] = got
            # the server's question isn't added to `said`: its words are the server's, and later steps' prompts treat
            # what's there as the person's
            run.event("user_answer", node=p.node, elicitation=p.payload["qid"], action=got["action"])
            return await self.advance(run)
        if p.kind == "question":       # every later decision in this run sees it, not just the step that asked
            run.said.append({"step": p.node, "question": str(p.payload.get("question", "")), "answer": text})
        if p.kind == "question" and p.payload.get("then") == "checkpoint":     # the step decides again, knowing this
            run.answers[_step_key(run.plan.node(p.node), p.payload.get("branch"))] = text
        elif p.kind == "question":
            why = p.payload.get("why")         # what the user was told, kept so later steps and the answer know it
            self._skip(run, run.plan.node(p.node), p.payload, f"{why}; you said: {text}" if why else f"you said: {text}")
        else:
            run.notes.append(f"You said: {text}")
        run.event("user_answer", node=p.node, text=text)
        return await self.advance(run)


    def _asker(self: Executor, run: Run, node: PlanNode, card: ToolCard,
               key: str) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
        """Where a tool's question to the person goes (MCP elicitation; the question is read and checked in
        domain/elicitation.py). Returns the answer for the server: {"action": "accept" | "decline" | "cancel", ...}."""
        async def ask(q: dict[str, Any]) -> dict[str, Any]:
            qid = question_id(card.name, q)
            saved = run.elicited.get(f"{key}|{qid}")
            if saved is not None:              # answered before the step ran again: the server gets it at once
                replays = run.elicit_replays[key] = run.elicit_replays.get(key, 0) + 1
                if replays > ELICIT_MAX_REPLAYS:   # the same question over and over: a loop, not a conversation
                    run.event("elicitation", node=node.id, tool=card.name, question=qid, answered="looping")
                    return {"action": "cancel"}
                run.event("elicitation", node=node.id, tool=card.name, question=qid, answered="saved")
                return saved
            if key in run.deferred:            # this call already let one question go unanswered: it won't wait again
                return {"action": "cancel"}
            asked = run.elicit_count.get(key, 0)
            if asked >= ELICIT_MAX_PER_STEP:
                run.notes.append(f"{card.app} kept asking questions; Atlas stopped after {ELICIT_MAX_PER_STEP}")
                run.event("elicitation", node=node.id, tool=card.name, question=qid, answered="too_many")
                return {"action": "cancel"}
            run.elicit_count[key] = asked + 1
            if q.get("refused"):
                run.notes.append(f"{card.app} asked something Atlas didn't pass on: {q['refused']}")
                run.event("elicitation", node=node.id, tool=card.name, question=qid, answered="refused", why=q["refused"])
                return {"action": "decline"}
            fields = q.get("fields") or []
            options = (fields[0]["options"] or (["Yes", "No"] if fields[0]["type"] == "boolean" else [])) \
                if len(fields) == 1 else []
            payload = {"question": as_question(q, card.app, repeats=card.risk is not Risk.READ), "elicitation": q,
                       "key": key, "qid": qid, "tool": card.name, "options": options}
            got = await self._wait_live(run, node, payload) if self.elicit_wait_s > 0 else None
            if got is None or got.get("stop"):
                run.deferred[key] = payload    # the step pauses with it once this call is over (see _invoke)
                run.event("elicitation", node=node.id, tool=card.name, question=qid, answered="later")
                return {"action": "cancel"}
            run.elicited[f"{key}|{qid}"] = got
            run.event("elicitation", node=node.id, tool=card.name, question=qid, answered=got.get("action"))
            await self._save(run)
            return got
        return ask


    async def _wait_live(self: Executor, run: Run, node: PlanNode, payload: dict[str, Any]) -> dict[str, Any] | None:
        """The question on screen, the call held open: the answer if one comes in time, else None. One question per
        run at a time; a second waits its turn (and its wait counts, so a slow first one can push it to pause)."""
        async with run.ask_lock:
            run.status, run.pending = "waiting", Pending("question", node.id, {**payload, "live": True})
            run.event("paused", kind="question", node=node.id, live=True)
            fut = self.live.open(run.id, run.principal.user_id, payload["elicitation"])
            started = time.monotonic()
            run.asking += 1
            try:
                await self._save(run)
                return await asyncio.wait_for(asyncio.shield(fut), self.elicit_wait_s)
            except TimeoutError:
                return None
            finally:
                run.asking -= 1
                run.waiting_s += time.monotonic() - started
                self.live.close(run.id)
                run.status, run.pending = "running", None

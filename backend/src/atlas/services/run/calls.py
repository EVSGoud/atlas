# mypy: disable-error-code="misc"
"""Calling one tool: claiming the call so it never runs twice, retries, time limits, and undoing calls (saga compensation).

Part of the Executor (engine.py): a mixin whose methods run on the Executor itself."""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any

from atlas.domain.guardrails.output_guard import inspect_tool_output
from atlas.domain.journal import JournalEntry
from atlas.domain.models import PlanNode, Risk, SagaType, ToolCard, ToolResult
from atlas.domain.policy import Effect
from atlas.domain.refs import resolve
from atlas.domain.tool_args import check_args
from atlas.infra.adapters.base import CallContext, NotConnected
from atlas.services.reactive import check_postconditions, classify, output_problem, soft_error
from atlas.services.run.helpers import (
    _fingerprint,
    _for_audit,
    _repeatable,
    _stamp,
    _step_key,
)
from atlas.services.run.limits import (
    MAX_UNASKED_ITEMS,
    UNSURE,
)
from atlas.services.run.state import Pending, Run, _Held, _Pause, _Stale

if TYPE_CHECKING:
    from atlas.services.run.engine import Executor


class Calls:
    def _claim(self: Executor, run: Run, node_id: str, stamp: str, branch: str | None = None) -> None:
        """The moment a step's call begins, after it has its turn (a slot, the app's write lock). Until now an edit could
        still change it; from now it can't. The check and the call have no wait between them, so no edit can land in the
        gap: if the step's definition is no longer the one its arguments came from, it starts again instead."""
        current = next((n for n in run.plan.nodes if n.id == node_id), None)
        if current is None or _stamp(current) != stamp:
            raise _Stale(node_id)
        if branch is not None and node_id in run.tripped:    # another item of this loop has failed: wait for its decision
            raise _Held(node_id)
        run.begun.add(node_id)


    async def _invoke(self: Executor, run: Run, node: PlanNode, card: ToolCard, args: dict[str, Any],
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
        many = run.fanout.get(node.id, 0) if card.risk is not Risk.READ else 0
        why = (UNSURE if key in run.interrupted else
               f"it's one of {many} changes this step makes" if many > MAX_UNASKED_ITEMS else
               decision.reasons[-1] if decision.effect is Effect.ASK else self._outbound(run, node, card, args, branch))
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
        ask = self._asker(run, node, card, key)
        try:
            while True:
                res = await self._call(run, card, args, step=True, node=node.id, branch=branch, stamp=_stamp(node),
                                       ask=ask)
                if res.ok and b.kind != "native" and (problem := soft_error(res.data)):
                    res = ToolResult(ok=False, error=problem, status=res.status)
                outcome = classify(res.status, res.ok)
                if outcome != "transient" or attempt >= b.max_retries or not (repeatable or res.status == 429):
                    break
                attempt += 1
                run.event("retry", node=node.id, branch=branch, attempt=attempt, status=res.status)
                await asyncio.sleep(self.retry_delay * (2 ** (attempt - 1)))
        except _Pause:                 # the call came back asking for a sign-in: it isn't under way any more
            if not repeatable:
                run.inflight.pop(key, None)
                run.unsaved = True
            raise
        if not repeatable:
            run.inflight.pop(key, None)
            run.unsaved = True
        asked = run.deferred.pop(key, None)
        if asked is not None and not res.ok:
            # the tool asked the person something and no answer came in time: it was told "cancelled", so this call
            # didn't do its job. The question is saved; once answered, this step runs again and gets the answer.
            # (A tool that went ahead anyway and succeeded keeps its result: running it again could do it twice.)
            raise _Pause(Pending("question", node.id, {**asked, "branch": branch, "ctx": ctx or {}}))
        run.calls.append({"tool": card.name, "ok": res.ok})      # what the reply says was done, from code, not the model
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
        problem = output_problem(res.data, b.expected_output, strict=card.source in ("native", "contract"))
        if problem:                    # the checkpoint sees exactly what's wrong, and what came back
            run.event("unexpected", node=node.id, branch=branch, outcome="bad_shape", problem=problem[:300])
            return "bad_shape", {"problem": problem, "result": res.data}
        label = check_postconditions(res.data, b.postconditions)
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


    @staticmethod
    async def _timed(run: Run, call: Awaitable[ToolResult], limit: float) -> ToolResult:
        """The call, cut off after `limit` seconds of work. Time it spends waiting on the person's answer to its own
        question doesn't count: a two-minute wait for "how many people?" isn't the tool being slow."""
        task = asyncio.ensure_future(call)
        base, end = run.waiting_s, time.monotonic() + limit
        try:
            while True:
                if run.asking:
                    left = 1.0
                else:
                    left = end + (run.waiting_s - base) - time.monotonic()
                    if left <= 0:
                        raise TimeoutError
                done, _ = await asyncio.wait({task}, timeout=left)
                if done:
                    return task.result()
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task


    async def _call(self: Executor, run: Run, card: ToolCard, args: dict[str, Any], *, step: bool = False,
                    node: str | None = None, branch: str | None = None, stamp: str | None = None, ask: Any = None):
        adapter = run.c.adapters[card.binding.kind]
        ref = card.binding.auth_ref
        run.slots = run.slots or asyncio.Semaphore(self.budget.max_parallel)
        one_at_a_time = nullcontext() if card.risk is Risk.READ else run.writes.setdefault(card.app, asyncio.Lock())
        try:
            async with one_at_a_time, run.slots:
                if stamp is not None and node is not None:
                    self._claim(run, node, stamp, branch)
                run.tool_calls += 1                    # a call that was held or restarted before it began isn't one
                started = time.perf_counter()
                try:
                    res = await self._timed(run, adapter.call(card, args, CallContext(
                        principal=run.principal, vault=run.c.vault, extra={"ask": ask} if ask else {})),
                        card.binding.timeout_s)
                finally:
                    run.timings.setdefault("tools", []).append(
                        {"tool": card.name, "ms": round((time.perf_counter() - started) * 1000)})
        except NotConnected as e:
            raise _Pause(self._connect(run, card.name, [e.auth_ref],
                                       "" if e.reason == "not connected" else e.reason)) from e
        except TimeoutError:
            res = ToolResult(ok=False, error="timeout", status=504)
        run.audit.append({"event": "tool_call", "tool": card.name, "node": node, "branch": branch, "args": _for_audit(args),
                          "ok": res.ok, "status": res.status, "result": _for_audit(res.data if res.ok else res.error)})
        if res.status == 401 and ref and step:          # only plan steps pause; backups and undo report failure
            # the saved credential no longer works: stop using it and ask the user to reconnect,
            # then this step runs again (the assistant first tries a silent refresh for OAuth)
            wants = getattr(run.c.vault, "wants", {})
            reason = (f"{card.app} needs more access than the sign-in gave" if ref in wants
                      else f"{card.app} rejected the saved credential")
            run.c.vault.reject(ref, reason)
            run.event("credential_rejected", tool=card.name, app=ref)
            raise _Pause(self._connect(run, card.name, [ref], reason))
        return res


    # ================================================================ saga compensation
    async def _compensate(self: Executor, run: Run, entries: list[JournalEntry], reason: str) -> list[str]:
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

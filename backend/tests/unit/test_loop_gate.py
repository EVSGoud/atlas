"""A failing item of a loop: one rethink for the loop, not one per item, decided when nothing of the loop is running.

    an item that fails is kept; items that haven't started when it fails wait (they make no call the step may lose)
    when the round is over the failures are decided one at a time, and a rewritten step runs for every item not done
    an item's own retry failing is decided in place, no deadlock
    a loop step costs at most MAX_LOOP_RETHINKS decisions; what is left after that is reported, not dropped
    when nothing has worked yet the step itself may be rewritten; when some items have, it is fixed for the item

Every run is under a timeout: a deadlock fails the test, it doesn't hang it.
"""
import asyncio
from typing import Any

from atlas.domain.models import ToolResult
from atlas.services.executor import MAX_LOOP_RETHINKS, Budget
from atlas.services.run import steps
from tests.unit.test_harness_guards import READ, Tools, start, step

OK = ToolResult(ok=True, status=200, data={"text": "fine"})
NOT_FOUND = ToolResult(ok=False, status=404, error="no such file")
ANSWER = {"answer": {"reply": "Done."}}
STEP_FIX = {"action": "edit_plan", "reason": "the files are named fixed-<n>",
            "edits": [{"op": "set_args", "id": "each", "args": {"q": "fixed-${item.n}"}}]}


def items(n: int) -> ToolResult:
    return ToolResult(ok=True, status=200, data={"items": [{"n": str(i)} for i in range(n)]})


class Files(Tools):
    """find lists n items; opening works only for names `works` accepts."""

    def __init__(self, n: int, works) -> None:  # type: ignore[no-untyped-def]
        super().__init__()
        self.n, self.works = n, works

    async def call(self, c, args, ctx):  # type: ignore[no-untyped-def]
        self.calls.append((c.name, args))
        q = str(args["q"])
        if q == "find":
            return items(self.n)
        await asyncio.sleep(0)                                  # a real call takes a moment: the others get their turn
        return OK if self.works(q) else NOT_FOUND


def slow(llm, seconds: float = 0.05):  # type: ignore[no-untyped-def]
    """A model that takes a moment to decide, as a real one does: the time in which parked items would fire."""
    decide = llm.json

    async def json(**kw):  # type: ignore[no-untyped-def]
        await asyncio.sleep(seconds)
        return await decide(**kw)
    llm.json = json


def loop(n: int, works, script, slots: int = 5):  # type: ignore[no-untyped-def]
    nodes = [step("find", READ, args={"q": "find"}),
             step("each", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.n}"})]
    tools = Files(n, works)
    ex, ctx, llm, tools, _, run = start(nodes, {**ANSWER, **script}, tools, budget=Budget(max_parallel=slots))
    return ex, ctx, llm, tools, run


async def go(ex, run, ctx):  # type: ignore[no-untyped-def]
    return await asyncio.wait_for(ex.advance(run, ctx), 10)


def repairs(llm):  # type: ignore[no-untyped-def]
    return [e for e in llm.log if e["purpose"].startswith("repair")]


# ---------------------------------------------------------------- the situation: every item fails the same way
async def test_eight_items_on_two_slots_all_failing_cost_one_decision_and_no_calls_for_the_parked():
    seen: list[int] = []
    ex, ctx, llm, tools, run = loop(8, lambda q: q.startswith("fixed"), {}, slots=2)

    def decide(system: str, user: str) -> dict[str, Any]:
        seen.append(len(tools.calls))                           # how many calls had been made when it was decided
        return STEP_FIX
    llm.script["repair"] = decide
    slow(llm)
    run = await go(ex, run, ctx)
    assert len(repairs(llm)) == 1                               # not one per item
    assert seen[0] <= 1 + 2                                     # the find, and the two that were running: nothing parked fired
    assert sorted(a["q"] for _, a in tools.calls[1:] if a["q"].startswith("fixed")) == [f"fixed-{i}" for i in range(8)]
    assert run.status == "done" and not run.tripped and not run.deciding


async def test_the_same_with_room_for_every_item_still_asks_once():
    ex, ctx, llm, tools, run = loop(4, lambda q: q.startswith("fixed"), {"repair": [STEP_FIX]})
    run = await go(ex, run, ctx)
    assert len(repairs(llm)) == 1 and run.status == "done"


# ---------------------------------------------------------------- no deadlock
async def test_the_item_being_rethought_can_fail_again_without_waiting_on_itself():
    first = {"action": "retry_with_args", "reason": "try this", "args": {"q": "wrong-0"}}
    second = {"action": "retry_with_args", "reason": "and this", "args": {"q": "fixed-0"}}
    ex, ctx, llm, tools, run = loop(1, lambda q: q.startswith("fixed"), {"repair": [first, second]})
    slow(llm)
    run = await go(ex, run, ctx)
    assert len(repairs(llm)) == 2 and run.status == "done"
    assert [a["q"] for _, a in tools.calls[1:]] == ["0", "wrong-0", "fixed-0"]


async def test_a_question_to_the_user_leaves_the_loop_free():
    ask = {"action": "ask_user", "reason": "which file", "question": "Which file did you mean?"}
    ex, ctx, llm, tools, run = loop(2, lambda q: False, {"repair": [ask, ask]})
    run = await go(ex, run, ctx)
    assert run.status == "waiting" and run.pending and run.pending.kind == "question"
    assert not run.tripped and not run.deciding


async def test_a_loop_that_cannot_be_fixed_stops_and_does_not_hang():
    def decide(system: str, user: str) -> dict[str, Any]:
        return {"action": "retry_with_args", "reason": "again", "args": {"q": f"try-{len(llm.log)}"}}
    ex, ctx, llm, tools, run = loop(3, lambda q: False, {"repair": decide})
    run = await go(ex, run, ctx)
    assert run.status in ("done", "failed") and len(repairs(llm)) < 30
    assert run.checks.get("loop:each", 0) <= MAX_LOOP_RETHINKS


async def test_items_that_each_need_their_own_fix_are_all_fixed_one_after_another():
    def own(system: str, user: str) -> dict[str, Any]:
        n = user.split('"item": "each[')[1].split("]")[0]
        return {"action": "retry_with_args", "reason": "its own name", "args": {"q": f"fixed-{n}"}}
    ex, ctx, llm, tools, run = loop(8, lambda q: q.startswith("fixed"), {"repair": own}, slots=2)
    slow(llm, 0.01)
    run = await go(ex, run, ctx)
    assert len(repairs(llm)) == 8 and run.status == "done"                 # each item needed its own decision
    assert sorted(a["q"] for _, a in tools.calls[1:] if a["q"].startswith("fixed")) == [f"fixed-{i}" for i in range(8)]
    assert not any("rethought" in n for n in run.notes)


# ---------------------------------------------------------------- one item's own problem stays its own
async def test_when_some_items_have_worked_the_step_is_not_rewritten_for_all():
    ok_items = {"0", "1", "fixed-2"}
    ex, ctx, llm, tools, run = loop(3, lambda q: q in ok_items, {"repair": [
        STEP_FIX, {"action": "retry_with_args", "reason": "this one is named fixed-2", "args": {"q": "fixed-2"}}]})
    run = await go(ex, run, ctx)
    assert run.plan.node("each").args == {"q": "${item.n}"}     # as the planner wrote it
    assert [e["event"] for e in run.trace].count("repair_unworkable") == 1
    assert sorted(a["q"] for _, a in tools.calls[1:]) == ["0", "1", "2", "fixed-2"]


async def test_two_items_with_their_own_problems_are_decided_one_after_the_other():
    skip = {"action": "skip_with_note", "reason": "that file is gone"}
    ex, ctx, llm, tools, run = loop(10, lambda q: int(q) not in (3, 7), {"repair": [skip, skip]}, slots=2)
    run = await go(ex, run, ctx)
    assert len(repairs(llm)) == 2 and run.status == "done"
    assert sum(1 for _, a in tools.calls[1:] if a["q"] != "find") == 10    # every item was tried once


async def test_a_loop_where_nothing_goes_wrong_costs_nothing_extra():
    ex, ctx, llm, tools, run = loop(6, lambda q: True, {})
    run = await go(ex, run, ctx)
    assert repairs(llm) == [] and not run.tripped and not run.deciding and run.status == "done"


# ---------------------------------------------------------------- the cap ends in a note, not in silence
async def test_items_left_when_the_decisions_run_out_are_reported_not_dropped(monkeypatch):
    monkeypatch.setattr(steps, "MAX_LOOP_RETHINKS", 2)              # where the loop reads it

    def own(system: str, user: str) -> dict[str, Any]:
        n = user.split('"item": "each[')[1].split("]")[0]
        return {"action": "retry_with_args", "reason": "its own name", "args": {"q": f"fixed-{n}"}}
    ex, ctx, llm, tools, run = loop(5, lambda q: q.startswith("fixed"), {"repair": own}, slots=1)
    run = await go(ex, run, ctx)
    assert len(repairs(llm)) == 2
    states = {b: r["status"] for b, r in run.partial["each"].items()}
    assert sorted(b for b, s in states.items() if s == "ok") == ["each[0]", "each[1]"]
    assert sorted(b for b, s in states.items() if s == "skipped") == ["each[2]", "each[3]", "each[4]"]
    assert sum("rethought 2 times" in n for n in run.notes) == 3          # each says what happened to it
    assert [e["event"] for e in run.trace].count("loop_gave_up") == 3


async def test_what_is_decided_in_a_round_never_overlaps_a_running_call_of_the_loop():
    """The decision is made with nothing of the loop running: the model is never asked while an item's call is out."""
    out: dict[str, Any] = {"n": 0, "during": []}

    class Counting(Files):
        async def call(self, c, args, ctx):  # type: ignore[no-untyped-def]
            out["n"] += 1
            try:
                return await super().call(c, args, ctx)
            finally:
                out["n"] -= 1
    nodes = [step("find", READ, args={"q": "find"}),
             step("each", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.n}"})]
    tools = Counting(6, lambda q: q.startswith("fixed"))
    ex, ctx, llm, tools, _, run = start(nodes, {**ANSWER}, tools, budget=Budget(max_parallel=3))

    def decide(system: str, user: str) -> dict[str, Any]:
        out["during"].append(out["n"])
        return STEP_FIX
    llm.script["repair"] = decide
    run = await go(ex, run, ctx)
    assert out["during"] == [0] and run.status == "done"


# ---------------------------------------------------------------- loops that overlap, and a loop that is paused
async def test_two_loops_failing_at_the_same_time_are_each_decided_once():
    nodes = [step("find", READ, args={"q": "find"}),
             step("a", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.n}"}),
             step("b", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.n}"})]
    ex, ctx, llm, tools, _, run = start(nodes, ANSWER, Files(4, lambda q: q.startswith("fixed")),
                                        budget=Budget(max_parallel=2))

    def decide(system: str, user: str) -> dict[str, Any]:
        sid = "a" if '"item": "a[' in user else "b"
        return {"action": "edit_plan", "reason": "named fixed-<n>",
                "edits": [{"op": "set_args", "id": sid, "args": {"q": "fixed-${item.n}"}}]}
    llm.script["repair"] = decide
    slow(llm)
    run = await go(ex, run, ctx)
    assert len(repairs(llm)) == 2 and run.status == "done"                 # one per loop, not one per item
    for sid in "ab":
        assert all(r["status"] == "ok" for r in run.partial[sid].values()) and len(run.partial[sid]) == 4
    assert not run.tripped and not run.deciding


async def test_a_loop_that_asked_the_user_carries_on_from_the_answer():
    ask = {"action": "ask_user", "reason": "which names", "then": "checkpoint", "question": "What are the files called?"}
    ex, ctx, llm, tools, run = loop(3, lambda q: q.startswith("fixed"), {"repair": [ask, STEP_FIX]})
    run = await go(ex, run, ctx)
    assert run.status == "waiting" and run.pending and run.pending.kind == "question"
    run = await asyncio.wait_for(ex.answer(run, ctx, "they are called fixed-<n>"), 10)
    assert run.status == "done" and all(r["status"] == "ok" for r in run.partial["each"].values())
    assert len(repairs(llm)) == 2 and not run.tripped and not run.deciding

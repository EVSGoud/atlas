"""Edits while steps run in parallel. Everything runs on one thread, so nothing is torn; what can go wrong is the
points where a step waits (for its turn, a save, a backup, a model). The rule:

    a step is editable until its call begins; its call begins at one moment (`Executor._claim`), with no wait between
    checking that its definition is still the one its arguments came from and starting the call.

Each test forces the order with events instead of relying on timing.
"""
import asyncio
from typing import Any

from atlas.domain.models import ToolResult
from atlas.services.executor import Budget
from tests.unit.test_harness_guards import READ, Tools, start, step

OK = ToolResult(ok=True, status=200, data={"text": "fine"})
ANSWER = {"answer": {"reply": "Done."}}


class Gated(Tools):
    """A tool whose calls wait at a gate named by their `q` argument, and say when they have begun."""

    def __init__(self) -> None:
        super().__init__()
        self.gates: dict[str, asyncio.Event] = {}
        self.entered: dict[str, asyncio.Event] = {}

    def hold(self, *names: str) -> None:
        for n in names:
            self.gates[n], self.entered[n] = asyncio.Event(), asyncio.Event()

    async def call(self, c, args, ctx):  # type: ignore[no-untyped-def]
        q = str(args.get("q"))
        self.calls.append((c.name, args))
        if q in self.gates:
            self.entered[q].set()
            await self.gates[q].wait()
        res = self.script.get(c.name, OK)
        return res.pop(0) if isinstance(res, list) else res


def begin(nodes, parallel, tools, script=None):  # type: ignore[no-untyped-def]
    ex, ctx, llm, tools, _, run = start(nodes, script or ANSWER, tools, budget=Budget(max_parallel=parallel))
    return ex, ctx, llm, tools, run, asyncio.create_task(ex.advance(run, ctx))


def set_args(step_id: str, **args: Any) -> list[dict[str, Any]]:
    return [{"op": "set_args", "id": step_id, "args": args}]


async def arrived(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), 5)          # a step that never gets there fails the test, not hangs it


async def settle() -> None:
    for _ in range(5):                     # let every step that can reach its wait get there
        await asyncio.sleep(0)


# ---------------------------------------------------------------- a step that hasn't begun takes the edit
async def test_a_step_waiting_for_its_turn_runs_the_edited_version():
    tools = Gated()
    tools.hold("a")
    nodes = [step("a", READ, args={"q": "a"}), step("b", READ, args={"q": "old"})]
    ex, ctx, llm, tools, run, task = begin(nodes, 1, tools)      # one slot: "a" holds it, "b" has its arguments but waits
    await arrived(tools.entered["a"])
    await settle()
    ok, why, _ = await ex._reshape(run, run.plan.node("a"), "b should read something else", edits=set_args("b", q="new"))
    assert ok, why                                                # b is editable: its call hasn't begun
    tools.gates["a"].set()
    await asyncio.wait_for(task, 5)
    assert [a["q"] for _, a in tools.calls] == ["a", "new"]       # and it ran as edited, not as it was when it got its args
    assert "b" in run.begun


async def test_a_step_whose_call_has_begun_cannot_be_edited():
    tools = Gated()
    tools.hold("a", "b")
    nodes = [step("a", READ, args={"q": "a"}), step("b", READ, args={"q": "b"})]
    ex, ctx, llm, tools, run, task = begin(nodes, 2, tools)
    await arrived(tools.entered["a"])
    await arrived(tools.entered["b"])
    ok, why, _ = await ex._reshape(run, run.plan.node("a"), "too late", edits=set_args("b", q="new"))
    assert not ok and "already started" in why
    tools.gates["a"].set()
    tools.gates["b"].set()
    await asyncio.wait_for(task, 5)
    assert [a["q"] for _, a in tools.calls] == ["a", "b"]


async def test_a_step_removed_while_it_waits_never_calls_anything():
    tools = Gated()
    tools.hold("a")
    nodes = [step("a", READ, args={"q": "a"}), step("b", READ, args={"q": "b"})]
    ex, ctx, llm, tools, run, task = begin(nodes, 1, tools)
    await arrived(tools.entered["a"])
    await settle()
    ok, why, _ = await ex._reshape(run, run.plan.node("a"), "b isn't needed", edits=[{"op": "remove", "id": "b"}])
    assert ok, why
    tools.gates["a"].set()
    run = await asyncio.wait_for(task, 5)
    assert [a["q"] for _, a in tools.calls] == ["a"] and "b" not in run.state
    assert run.status == "done"


async def test_items_waiting_for_a_slot_take_an_edit_and_the_ones_running_do_not():
    tools = Gated()
    tools.hold("1", "2")
    items = ToolResult(ok=True, status=200, data={"items": [{"n": str(i)} for i in range(1, 5)]})
    nodes = [step("find", READ, args={"q": "find"}),
             step("each", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.n}"})]
    tools.script = {READ.name: [items] + [OK] * 10}               # "find" isn't gated; the items 1 and 2 are
    ex, ctx, llm, tools, run, task = begin(nodes, 2, tools)
    await arrived(tools.entered["1"])
    await arrived(tools.entered["2"])                               # two items running; 3 and 4 have their arguments, waiting
    await settle()
    ok, why, _ = await ex._reshape(run, run.plan.node("each"), "number them", edits=set_args("each", q="item-${item.n}"))
    assert ok, why
    tools.gates["1"].set()
    tools.gates["2"].set()
    await asyncio.wait_for(task, 5)
    qs = sorted(a["q"] for _, a in tools.calls[1:])
    # the two running kept their arguments; the two waiting got the edit
    assert qs == ["1", "2", "item-3", "item-4"]


# ---------------------------------------------------------------- edits that race with each other
async def test_two_failures_editing_the_same_step_both_land_one_after_the_other():
    nodes = [step("a", READ, args={"q": "a"}), step("c", READ, args={"q": "c", "x": "0"})]
    ex, ctx, llm, tools, _, run = start(nodes, ANSWER, Tools({READ.name: OK}))
    run.ctx = ctx
    first, second = await asyncio.gather(
        ex._reshape(run, run.plan.node("a"), "one", edits=set_args("c", x="1")),
        ex._reshape(run, run.plan.node("a"), "two", edits=set_args("c", q="two")))
    assert first[0] and second[0]
    assert run.plan.node("c").args == {"q": "two", "x": "1"}      # neither edit was lost


async def test_a_replan_written_for_an_older_plan_is_sent_back():
    nodes = [step("a", READ, args={"q": "a"}), step("c", READ, args={"q": "c"})]
    ex, ctx, llm, tools, _, run = start(nodes, ANSWER, Tools({READ.name: OK}))
    run.ctx = ctx
    writing, release = asyncio.Event(), asyncio.Event()

    async def slow_draft(run_, at, reason, reach):  # type: ignore[no-untyped-def]
        writing.set()
        await release.wait()                                      # the model is still writing
        return [{"id": "z", "type": "tool", "capability": READ.capabilities[0], "args": {"q": "z"}}]

    ex._draft = slow_draft  # type: ignore[method-assign]
    drafting = asyncio.create_task(ex._reshape(run, run.plan.node("a"), "start over"))
    await writing.wait()
    ok, why, _ = await ex._reshape(run, run.plan.node("a"), "meanwhile", edits=set_args("c", q="changed"))
    assert ok, why                                                # another change lands while the first is being written
    release.set()
    ok, why, _ = await drafting
    assert not ok and "changed while these steps were being written" in why
    assert run.plan.node("c").args == {"q": "changed"}            # and the one that landed is intact


# ---------------------------------------------------------------- a loop item's own problem stays its own
async def test_a_problem_with_one_item_does_not_rewrite_the_step_for_all():
    items = ToolResult(ok=True, status=200, data={"items": [{"name": "a", "path": "d/a"}, {"name": "b", "path": "d/b"},
                                                            {"name": "c"}]})
    nodes = [step("find", READ, args={"q": "x"}),
             step("open", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.path}"})]
    whole = {"action": "edit_plan", "reason": "use the name",
             "edits": [{"op": "set_args", "id": "open", "args": {"q": "d/${item.name}"}}]}
    just_this = {"action": "retry_with_args", "reason": "this one has only a name", "args": {"q": "d/${item.name}"}}
    ex, ctx, llm, tools, _, run = start(nodes, {"repair": [whole, just_this], **ANSWER},
                                        Tools({READ.name: [items, OK, OK, OK]}))
    run = await ex.advance(run, ctx)
    assert run.plan.node("open").args == {"q": "${item.path}"}    # the step is as the planner wrote it
    assert sorted(a["q"] for _, a in tools.calls[1:]) == ["d/a", "d/b", "d/c"]
    assert [e["event"] for e in run.trace].count("repair_unworkable") == 1


async def test_a_step_that_is_wrong_for_every_item_is_rewritten_once_for_all():
    items = ToolResult(ok=True, status=200, data={"items": [{"name": "a", "path": "d/a"}, {"name": "b", "path": "d/b"}]})
    nodes = [step("find", READ, args={"q": "x"}),
             step("open", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.file}"})]
    fix = {"action": "edit_plan", "reason": "the field is path",
           "edits": [{"op": "set_args", "id": "open", "args": {"q": "${item.path}"}}]}
    ex, ctx, llm, tools, _, run = start(nodes, {"repair": [fix], **ANSWER}, Tools({READ.name: [items, OK, OK]}))
    run = await ex.advance(run, ctx)
    assert sorted(a["q"] for _, a in tools.calls[1:]) == ["d/a", "d/b"]
    assert len([e for e in llm.log if e["purpose"].startswith("repair")]) == 1


# ---------------------------------------------------------------- what is saved
async def test_which_steps_have_begun_survives_a_pause_and_a_restart():
    from atlas.services.executor import Run
    nodes = [step("a", READ, args={"q": "a"})]
    ex, ctx, llm, tools, _, run = start(nodes, ANSWER, Tools({READ.name: OK}))
    await ex.advance(run, ctx)
    assert "a" in run.begun
    assert Run.restore(run.snapshot()).begun == {"a"}


# ---------------------------------------------------------------- the edit side has the same rule as the claim
async def test_a_step_that_begins_while_a_change_to_it_is_being_prepared_is_not_changed_behind_its_back():
    """Preparing a change can wait (to find the tool for a step it writes). If the step it changes gets its slot in that
    time, the change is refused: it must not be recorded for a step that is already running something else."""
    tools = Gated()
    tools.hold("a")
    nodes = [step("a", READ, args={"q": "a"}), step("b", READ, args={"q": "old"})]
    ex, ctx, llm, tools, run, task = begin(nodes, 1, tools)
    await arrived(tools.entered["a"])
    await settle()                                              # b has its arguments and waits for the slot
    binding, release = asyncio.Event(), asyncio.Event()
    router = ctx.router
    finder = router.resolve_capability

    async def slow_binding(*a, **kw):  # type: ignore[no-untyped-def]
        binding.set()
        await release.wait()                                    # finding the tool for the new step takes a while
        return await finder(*a, **kw)

    router.resolve_capability = slow_binding                    # type: ignore[method-assign]
    new_b = {"op": "replace", "id": "b", "step": {"type": "tool", "capability": READ.capabilities[0], "args": {"q": "new"}}}
    change = asyncio.create_task(ex._reshape(run, run.plan.node("a"), "b should read something else", edits=[new_b]))
    await arrived(binding)                                      # inside the wait: b isn't running yet, so it's editable
    tools.gates["a"].set()                                      # a finishes; b gets the slot and begins, with its old arguments
    await settle()
    release.set()
    ok, why, _ = await asyncio.wait_for(change, 5)
    await asyncio.wait_for(task, 5)
    assert [a["q"] for _, a in tools.calls] == ["a", "old"]     # b did run as it was
    assert not ok and "started while this change was being worked out" in why
    assert run.plan.node("b").args == {"q": "old"}              # and the plan doesn't claim it ran as something else

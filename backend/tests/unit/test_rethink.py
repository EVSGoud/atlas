"""The rethink: when a step is stuck, the model sees the whole run and may change anything not yet run. What's limited
is going in circles, not trying.

    edit_plan        add, replace, remove, set_args on steps that haven't run (the stuck one starts over as rewritten)
    replan           new steps for the rest, written in the decision itself, or by the planner's own prompt
    thinking step    can do the same (edits or nodes with its replan) when its window is big enough to show it the tools
    stop             the run ends and says what was and wasn't done
    loops            the same decision, the same plan shape, or MAX_STALLED rethinks of one step without anything it
                     waits on getting done (warned on the last): that step is dropped, the rest carries on
    answers          everything the user says in a run is seen by every later decision and the reply
    still gated      anything a change brings in that's new or riskier is asked first; done steps never change
    turn-taking      parallel steps that each want a change to the plan take turns: none is lost
    fitted           the plain part of what a rethink reads is cut to a budget, keeping what's nearest
"""
import asyncio
from typing import Any

from atlas.domain.models import PlanNode, ToolResult
from atlas.services.executor import MAX_RESHAPES, MAX_STALLED, _view
from tests.unit.test_harness_guards import MAIL, NOTE, READ, WRITE, Router, Tools, start, step

FAIL = ToolResult(ok=False, error="no", status=404)
OK = ToolResult(ok=True, data={"text": "fine"}, status=200)


async def test_the_stuck_step_can_be_rewritten_and_runs_again_as_written():
    nodes = [step("n1", READ, args={"q": "109"})]
    edit = {"action": "edit_plan", "reason": "search by the full name",
            "edits": [{"op": "replace", "id": "n1", "step": {"id": "n1", "type": "tool", "capability": "read",
                                                              "args": {"q": "109.pdf"}}}]}
    ex, ctx, _, tools, _, run = start(nodes, {"repair": edit, "answer": {"reply": "ok"}}, Tools({READ.name: [FAIL, OK]}))
    run = await ex.advance(run, ctx)
    assert run.status == "done" and tools.calls == [(READ.name, {"q": "109"}), (READ.name, {"q": "109.pdf"})]
    assert run.plan.node("n1").origin == "replan" and any(e["event"] == "node_edited" for e in run.trace)


async def test_a_step_can_be_added_first_and_the_stuck_one_waits_for_it():
    nodes = [step("n1", NOTE, args={"q": "Ada"})]
    edit = {"action": "edit_plan", "reason": "look the full name up first",
            "edits": [{"op": "add", "step": {"id": "who", "type": "tool", "capability": "read", "args": {"q": "Ada"}}},
                      {"op": "set_args", "id": "n1", "args": {"q": "${who.text}"}}]}
    tools = Tools({NOTE.name: [FAIL, OK], READ.name: ToolResult(ok=True, data={"text": "Ada Lovelace"}, status=200)})
    ex, ctx, _, tools, _, run = start(nodes, {"repair": edit, "answer": {"reply": "ok"}}, tools)
    ex.confirm_outbound = False
    run = await ex.advance(run, ctx)
    assert [c for c, _ in tools.calls] == [NOTE.name, READ.name, NOTE.name]
    assert tools.calls[-1][1] == {"q": "Ada Lovelace"} and run.plan.node("n1").deps == ["r1_who"]


async def test_done_steps_and_approvals_cannot_be_edited():
    nodes = [step("n0", READ, args={"q": "a"}), step("n1", NOTE, deps=["n0"], args={"q": "x"})]
    edits = [{"action": "edit_plan", "reason": "x", "edits": [{"op": "remove", "id": "n0"}]},
             {"action": "skip_with_note", "reason": "fine"}]
    ex, ctx, *_, run = start(nodes, {"repair": edits, "answer": {"reply": "ok"}}, Tools({NOTE.name: FAIL}))
    run = await ex.advance(run, ctx)
    assert run.plan.node("n0") and any("already started or finished" in a for a in run.attempts)


async def test_a_whole_new_plan_can_come_in_the_decision_itself():
    nodes = [step("n1", NOTE, args={"q": "x"})]
    replan = {"action": "replan", "reason": "write it to a file instead",
              "nodes": [{"id": "save", "type": "tool", "capability": "write", "args": {"path": "n.txt", "text": "x"}}]}
    ex, ctx, llm, tools, _, run = start(nodes, {"repair": replan, "answer": {"reply": "ok"}}, Tools({NOTE.name: FAIL}))
    run = await ex.advance(run, ctx)
    assert not any(e["purpose"].startswith("replan") for e in llm.log)        # no second call to draft it
    assert "r1_save" in run.state


async def test_stop_ends_the_run_and_says_why():
    nodes = [step("n1", READ, args={"q": "a"}), step("n2", WRITE, deps=["n1"], args={"path": "x", "text": "y"})]
    stop = {"action": "stop", "reason": "the file isn't on this computer"}
    ex, ctx, _, tools, _, run = start(nodes, {"repair": stop, "answer": {"reply": "ok"}}, Tools({READ.name: FAIL}))
    run = await ex.advance(run, ctx)
    assert run.state["n2"] == "skipped" and WRITE.name not in [c for c, _ in tools.calls]
    assert "Stopped: the file isn't on this computer" in run.notes and run.status in ("failed", "partial")


async def test_a_step_going_nowhere_is_dropped_after_a_warning_and_the_rest_carries_on():
    nodes = [step("n1", READ, args={"q": "0"}), step("other", NOTE, args={"q": "fine"})]
    ideas = [{"action": "retry_with_args", "reason": f"try {i}", "args": {"q": str(i)}} for i in range(1, 10)]
    tools = Tools({READ.name: FAIL, NOTE.name: OK})
    ex, ctx, llm, tools, _, run = start(nodes, {"repair": ideas, "answer": {"reply": "ok"}}, tools)
    run = await ex.advance(run, ctx)
    rethinks = [e["user"] for e in llm.log if e["purpose"].startswith("repair")]
    assert len(rethinks) == MAX_STALLED and "This is the last try" in rethinks[-1]
    assert run.state == {"n1": "skipped", "other": "done"}            # not the whole run: just the step going nowhere
    assert any("tried 4 times without getting further" in n for n in run.notes) and run.status == "done"


async def test_a_success_in_an_unrelated_branch_does_not_buy_a_stuck_step_more_tries():
    nodes = [step("n1", READ, args={"q": "0"}), step("other", NOTE, args={"q": "fine"})]
    ideas = [{"action": "retry_with_args", "reason": f"try {i}", "args": {"q": str(i)}} for i in range(1, 10)]
    ex, ctx, llm, *_, run = start(nodes, {"repair": ideas, "answer": {"reply": "ok"}},
                                  Tools({READ.name: FAIL, NOTE.name: OK}))
    await ex.advance(run, ctx)
    assert sum(e["purpose"].startswith("repair") for e in llm.log) == MAX_STALLED


async def test_progress_resets_the_count():
    nodes = [step(f"n{i}", READ, args={"q": "a"}) for i in range(3)]
    for i in range(1, 3):
        nodes[i].deps = [f"n{i - 1}"]
    fix = [{"action": "retry_with_args", "reason": "x", "args": {"q": f"b{i}"}} for i in range(9)]
    results = [FAIL, FAIL, FAIL, OK] * 3                       # every step needs three tries
    ex, ctx, llm, tools, _, run = start(nodes, {"repair": fix, "answer": {"reply": "ok"}}, Tools({READ.name: results}))
    run = await ex.advance(run, ctx)
    assert run.status == "done" and sum(e["purpose"].startswith("repair") for e in llm.log) == 9


async def test_what_the_user_said_reaches_every_later_decision_and_the_reply():
    nodes = [step("n1", NOTE, args={"q": "x"}), step("n2", READ, deps=["n1"], args={"q": "y"})]
    script = {"repair": [{"action": "ask_user", "reason": "x", "question": "Which customer?"},
                         {"action": "skip_with_note", "reason": "fine"}],
              "answer": {"reply": "ok"}}
    ex, ctx, llm, *_, run = start(nodes, script, Tools({NOTE.name: FAIL}))
    run = await ex.answer(await ex.advance(run, ctx), ctx, "Ada Lovelace, not Ada Byron")
    assert run.said == [{"step": "n1", "question": "Which customer?", "answer": "Ada Lovelace, not Ada Byron"}]
    answer = next(e["user"] for e in llm.log if e["purpose"] == "answer")
    assert "Ada Lovelace, not Ada Byron" in answer


async def test_a_change_that_brings_in_a_riskier_tool_asks_first():
    nodes = [step("n1", READ, args={"q": "x"})]
    edit = {"action": "edit_plan", "reason": "mail it",
            "edits": [{"op": "add", "step": {"id": "m", "type": "tool", "capability": "send", "args": {"to": "a@b.io"}}}]}
    ex, ctx, _, tools, _, run = start(nodes, {"repair": edit, "answer": {"reply": "ok"}}, Tools({READ.name: FAIL}),
                                      menu=[READ.name, MAIL.name])
    run = await ex.advance(run, ctx)
    assert run.status == "waiting" and run.pending.node == "r1_ok" and MAIL.name not in [c for c, _ in tools.calls]


async def test_a_read_from_another_app_needs_no_approval_to_join():
    nodes = [step("n1", NOTE, args={"q": "Ada"})]
    edit = {"action": "edit_plan", "reason": "check the file first",
            "edits": [{"op": "add", "step": {"id": "r", "type": "tool", "capability": "read", "args": {"q": "Ada"}}}]}
    ex, ctx, _, tools, _, run = start(nodes, {"repair": [edit], "answer": {"reply": "ok"}}, Tools({NOTE.name: FAIL}))
    run = await ex.advance(run, ctx)
    added = next(n for n in run.plan.nodes if n.id == "r1_r")
    assert added.type is PlanNode.model_fields["type"].default and READ.name in [c for c, _ in tools.calls]


# ---------------------------------------------------------------- a thinking step can change the plan itself
def thinking(script: dict[str, Any], **kw: Any):  # type: ignore[no-untyped-def]
    nodes = [step("n1", READ, args={"q": "a"}),
             PlanNode(id="j", type="judgment", deps=["n1"], intent="decide what to do"),
             step("n2", WRITE, deps=["j"], args={"path": "x.txt", "text": "y"})]
    return start(nodes, {"answer": {"reply": "ok"}, **script}, Tools({READ.name: OK}), **kw)


async def test_a_thinking_step_writes_the_change_to_the_plan_when_it_is_shown_the_tools():
    edit = {"result": {}, "next": "replan", "reason": "use another file name",
            "edits": [{"op": "set_args", "id": "n2", "args": {"path": "y.txt"}}]}
    ex, ctx, llm, tools, _, run = thinking({"judgment": edit})
    run = await ex.advance(run, ctx)
    assert "Tools you can use if the plan has to change:" in llm.log[0]["user"]
    assert not any(e["purpose"].startswith("replan") for e in llm.log)         # no second call to write it
    assert run.plan.node("n2").args["path"] == "y.txt" and run.plan.node("n2").origin == "replan"
    assert run.status == "waiting" and run.pending.kind == "approval"           # what a model rewrote asks first
    assert run.pending.payload["calls"][0]["args"]["path"] == "y.txt" and WRITE.name not in [c for c, _ in tools.calls]


async def test_a_thinking_step_cannot_change_its_own_step_from_inside_it():
    edit = {"result": {}, "next": "replan", "reason": "x", "edits": [{"op": "remove", "id": "j"}]}
    ex, ctx, _, _, _, run = thinking({"judgment": edit})
    run = await ex.advance(run, ctx)
    assert any("deciding right now" in n for n in run.notes) and run.plan.node("j")


async def test_a_small_window_gets_no_tool_list_and_the_planners_prompt_writes_the_steps():
    steps = {"needs": [], "goal": "g", "nodes": [{"id": "w", "type": "tool", "capability": "write",
                                                  "args": {"path": "z.txt", "text": "y"}}]}
    ex, ctx, llm, *_, run = thinking({"judgment": {"result": {}, "next": "replan", "reason": "write it elsewhere"},
                                      "replan": steps})
    ctx.llm.prompt_chars = 20_000                                               # type: ignore[attr-defined]
    run = await ex.advance(run, ctx)
    assert "Tools you can use if the plan has to change" not in llm.log[0]["user"]
    drafted = next(e for e in llm.log if e["purpose"].startswith("replan"))
    assert "Capability menu:" in drafted["user"] and "This request is partly done" in drafted["user"]
    assert "r1_w" in run.state


async def test_a_rethink_deciding_to_replan_without_steps_gets_them_from_the_planners_prompt():
    nodes = [step("n1", NOTE, args={"q": "x"})]
    steps = {"needs": [], "goal": "g", "nodes": [{"id": "s", "type": "tool", "capability": "write",
                                                  "args": {"path": "n.txt", "text": "x"}}]}
    script = {"repair": {"action": "replan", "reason": "write it to a file"}, "replan": steps, "answer": {"reply": "ok"}}
    ex, ctx, llm, *_, run = start(nodes, script, Tools({NOTE.name: FAIL}))
    await ex.advance(run, ctx)
    drafted = [e for e in llm.log if e["purpose"].startswith("replan")]
    assert len(drafted) == 1 and "Capability menu:" in drafted[0]["user"] and "Already tried" in drafted[0]["user"]


async def test_the_plan_can_only_change_so_many_times():
    ex, ctx, *_, run = start([step("n1", READ, args={"q": "a"})], {}, Tools())
    run.ctx, run.replans = ctx, MAX_RESHAPES
    ok, why, _ = await ex._reshape(run, run.plan.node("n1"), "again", edits=[{"op": "remove", "id": "n1"}])
    assert not ok and f"changed {MAX_RESHAPES} times" in why


# ---------------------------------------------------------------- parallel steps take turns at changing the plan
class Slow(Router):
    """A router that lets other steps run while it works, as a real one does (search and binding are awaited)."""

    async def search(self, q: str, k: int = 8):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0)
        return await super().search(q, k)

    async def resolve_capability(self, cap, intent="", boost=None, within=None):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0)
        return await super().resolve_capability(cap, intent, boost, within)


def two_stuck(lock: bool):  # type: ignore[no-untyped-def]
    adds = [{"action": "edit_plan", "reason": name, "edits": [{"op": "add", "step": {
        "id": name, "type": "tool", "capability": "read", "args": {"q": name}}}]} for name in ("x", "y")]
    nodes = [step("n1", READ, args={"q": "a"}), step("n2", READ, args={"q": "b"})]
    tools = Tools({READ.name: [FAIL, FAIL, OK, OK]})
    ex, ctx, _, _, _, run = start(nodes, {"repair": adds, "answer": {"reply": "ok"}}, tools)
    ctx.router = Slow()                                                         # type: ignore[assignment]
    if not lock:
        class NoLock:
            async def __aenter__(self) -> None: ...
            async def __aexit__(self, *a: Any) -> None: ...
        run.plan_lock = NoLock()                                                # type: ignore[assignment]
    return ex, ctx, run


async def test_two_parallel_steps_that_both_change_the_plan_both_get_their_change():
    ex, ctx, run = two_stuck(lock=True)
    run = await ex.advance(run, ctx)
    ids = [n.id for n in run.plan.nodes]
    assert any(i.endswith("_x") for i in ids) and any(i.endswith("_y") for i in ids)


async def test_without_that_turn_taking_one_change_would_be_lost():
    """The control: the same two changes with the lock taken away. This is what the lock is for."""
    ex, ctx, run = two_stuck(lock=False)
    run = await ex.advance(run, ctx)
    ids = [n.id for n in run.plan.nodes]
    assert not (any(i.endswith("_x") for i in ids) and any(i.endswith("_y") for i in ids))


# ---------------------------------------------------------------- what a rethink reads is fitted
async def test_the_plain_part_of_the_view_is_cut_to_a_budget_keeping_what_is_nearest():
    nodes = [step(f"s{i}", READ, args={"q": str(i)}) for i in range(60)]
    nodes.append(step("stuck", READ, deps=["s0"], args={"q": "z"}))
    ex, ctx, *_, run = start(nodes, {}, Tools())
    for n in nodes[:60]:
        run.state[n.id] = "done"
    run.notes = [f"s{i}: skipped, " + "reason " * 40 for i in range(30)]
    run.attempts = [f"try {i}: " + "idea " * 50 for i in range(30)]
    full, _ = _view(run, "stuck")
    small, _ = _view(run, "stuck", 2_500)
    assert len(full) > 6_000 and len(small) <= 2_520
    assert "<- here" in small and "try 29" in small and "other steps are already done or skipped" in small

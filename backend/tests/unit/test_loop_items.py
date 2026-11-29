"""Inside a `foreach` step, `${item.field}` is the current element's field, as the planner is told to write it.
The run that showed this: find returned four files, the open step was written `${item.path}`, and every branch failed
before any tool ran: the item was `{"root": <file>}`, so only `${item.root.path}` worked, and the repair calls it set off
(eight of them) were all about our mismatch.

A repair's arguments are filled in the same way, and one that can't be is sent back, never to a tool as text.
"""
from atlas.domain.models import ToolResult
from tests.unit.test_harness_guards import READ, Tools, start, step

FILES = ToolResult(ok=True, status=200, data={"items": [{"name": "109.pdf", "path": "Downloads/109.pdf"},
                                                        {"name": "109-b.pdf", "path": "Downloads/109-b.pdf"}]})
OK = ToolResult(ok=True, status=200, data={"text": "fine"})
FAIL = ToolResult(ok=False, status=404, error="no such file")
ANSWER = {"answer": {"reply": "Opened them."}}


def loop(arg: str, script=None, results=None):  # type: ignore[no-untyped-def]
    nodes = [step("find", READ, args={"q": "109"}),
             step("open", READ, deps=["find"], foreach="${find.items}", args={"q": arg})]
    tools = Tools({READ.name: results or [FILES, OK, OK]})
    ex, ctx, llm, tools, _, run = start(nodes, script or ANSWER, tools)
    return ex, ctx, llm, tools, run


async def test_an_items_own_fields_are_read_directly():
    ex, ctx, llm, tools, run = loop("${item.path}")
    run = await ex.advance(run, ctx)
    assert [e["purpose"] for e in llm.log] == ["answer"]                      # no repair: nothing went wrong
    assert [a["q"] for _, a in tools.calls[1:]] == ["Downloads/109.pdf", "Downloads/109-b.pdf"]


async def test_item_root_still_works():
    ex, ctx, llm, tools, run = loop("${item.root.path}")
    await ex.advance(run, ctx)
    assert [a["q"] for _, a in tools.calls[1:]] == ["Downloads/109.pdf", "Downloads/109-b.pdf"]


async def test_a_plain_value_is_still_item_root():
    nodes = [step("find", READ, args={"q": "x"}), step("open", READ, deps=["find"], foreach="${find.names}",
                                                       args={"q": "${item.root}"})]
    tools = Tools({READ.name: [ToolResult(ok=True, status=200, data={"names": ["a", "b"]}), OK, OK]})
    ex, ctx, llm, tools, _, run = start(nodes, ANSWER, tools)
    await ex.advance(run, ctx)
    assert [a["q"] for _, a in tools.calls[1:]] == ["a", "b"]


async def test_a_field_called_root_does_not_hide_the_element():
    nodes = [step("find", READ, args={"q": "x"}), step("open", READ, deps=["find"], foreach="${find.items}",
                                                       args={"q": "${item.root.id}"})]
    tools = Tools({READ.name: [ToolResult(ok=True, status=200, data={"items": [{"id": 7, "root": "x"}]}), OK]})
    ex, ctx, llm, tools, _, run = start(nodes, ANSWER, tools)
    await ex.advance(run, ctx)
    assert tools.calls[1][1]["q"] == "7"                                       # the loop's own `root` wins


async def test_a_reference_that_is_wrong_is_still_caught_at_run_time():
    ex, ctx, llm, tools, run = loop("${item.nope}", {"repair": {"action": "skip_with_note", "reason": "no field"},
                                                     **ANSWER})
    run = await ex.advance(run, ctx)
    assert len(tools.calls) == 1 and any(e["purpose"].startswith("repair") for e in llm.log)


# ---------------------------------------------------------------- what a repair writes
def broken(repair):  # type: ignore[no-untyped-def]
    nodes = [step("n1", READ, args={"q": "a"})]
    ex, ctx, llm, tools, _, run = start(nodes, {"repair": repair, **ANSWER}, Tools({READ.name: [FAIL, OK]}))
    return ex, ctx, llm, tools, run


def retry(path: str) -> dict:  # type: ignore[type-arg]
    return {"action": "retry_with_args", "reason": "try the full name", "args": {"q": path}}


async def test_a_placeholder_in_a_repair_never_reaches_a_tool_as_text():
    ex, ctx, llm, tools, run = broken([retry("Downloads/${item.name}"), retry("fixed")])
    run = await ex.advance(run, ctx)
    assert all("${" not in a["q"] for _, a in tools.calls)
    assert [a["q"] for _, a in tools.calls] == ["a", "fixed"]                  # the second try was the one that ran
    assert [e["event"] for e in run.trace].count("repair_unworkable") == 1


async def test_a_reference_in_a_repair_is_filled_in_from_the_steps_own_scope():
    nodes = [step("find", READ, args={"q": "x"}),
             step("open", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.nope}"})]
    tools = Tools({READ.name: [FILES, OK, OK]})
    repair = {"action": "retry_with_args", "reason": "use the path", "args": {"q": "${item.path}"}}
    ex, ctx, llm, tools, _, run = start(nodes, {"repair": repair, **ANSWER}, tools)
    run.confirm_outbound = False
    await ex.advance(run, ctx)
    assert {a["q"] for _, a in tools.calls[1:]} == {"Downloads/109.pdf", "Downloads/109-b.pdf"}


# ---------------------------------------------------------------- one failure in a loop costs one rethink
MANY = ToolResult(ok=True, status=200, data={"items": [{"name": f"f{i}", "path": f"Downloads/f{i}.pdf"} for i in range(4)]})
FIX = {"action": "edit_plan", "reason": "the field is called path",
       "edits": [{"op": "set_args", "id": "open", "args": {"q": "${item.path}"}}]}


def wrong_loop(script):  # type: ignore[no-untyped-def]
    nodes = [step("find", READ, args={"q": "109"}),
             step("open", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.nope}"})]
    ex, ctx, llm, tools, _, run = start(nodes, script, Tools({READ.name: [MANY, OK, OK, OK, OK]}))
    return ex, ctx, llm, tools, run


def repairs(llm):  # type: ignore[no-untyped-def]
    return [e for e in llm.log if e["purpose"].startswith("repair")]


async def test_four_branches_with_the_same_wrong_reference_cost_one_repair_call():
    ex, ctx, llm, tools, run = wrong_loop({"repair": [FIX], **ANSWER})
    run = await ex.advance(run, ctx)
    assert len(repairs(llm)) == 1                                              # not one per item
    assert sorted(a["q"] for _, a in tools.calls[1:]) == [f"Downloads/f{i}.pdf" for i in range(4)]
    assert run.status == "done"


async def test_a_loop_branch_is_not_offered_a_whole_new_plan():
    ex, ctx, llm, tools, run = wrong_loop({"repair": [FIX], **ANSWER})
    await ex.advance(run, ctx)
    offered = repairs(llm)[0]["user"].split('"allowed_actions": ')[1].split("]")[0]
    assert "edit_plan" in offered and "replan" not in offered                  # a bad reference: its own step may change


async def test_a_loop_failure_that_is_not_a_bad_reference_may_still_rewrite_the_step_but_not_replan():
    nodes = [step("find", READ, args={"q": "109"}),
             step("open", READ, deps=["find"], foreach="${find.items}", args={"q": "${item.path}"})]
    skip = {"action": "skip_with_note", "reason": "gone"}
    ex, ctx, llm, tools, _, run = start(nodes, {"repair": [skip] * 4, **ANSWER},
                                        Tools({READ.name: [MANY, FAIL, FAIL, FAIL, FAIL]}))
    await ex.advance(run, ctx)
    offered = repairs(llm)[0]["user"].split('"allowed_actions": ')[1].split("]")[0]
    assert "edit_plan" in offered and "replan" not in offered and "patch_subtree" in offered


async def test_an_edit_that_reaches_past_the_loop_step_is_refused_and_the_model_decides_again():
    reach = {"action": "edit_plan", "reason": "also change find",
             "edits": [{"op": "set_args", "id": "open", "args": {"q": "${item.path}"}},
                       {"op": "set_args", "id": "find", "args": {"q": "other"}}]}
    ex, ctx, llm, tools, run = wrong_loop({"repair": [reach, FIX], **ANSWER})
    run = await ex.advance(run, ctx)
    assert [e["event"] for e in run.trace].count("repair_unworkable") == 1
    assert len(repairs(llm)) == 2 and run.status == "done"


async def test_if_the_rewrite_does_not_help_the_branches_ask_in_turn_and_it_is_still_bounded():
    still_wrong = {"action": "edit_plan", "reason": "try again",
                   "edits": [{"op": "set_args", "id": "open", "args": {"q": "${item.also_nope}"}}]}
    ex, ctx, llm, tools, run = wrong_loop({"repair": [still_wrong, {"action": "skip_with_note", "reason": "give up"},
                                                      {"action": "skip_with_note", "reason": "give up"},
                                                      {"action": "skip_with_note", "reason": "give up"},
                                                      {"action": "skip_with_note", "reason": "give up"}], **ANSWER})
    run = await ex.advance(run, ctx)
    assert run.status in ("done", "failed") and len(repairs(llm)) <= 8

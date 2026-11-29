"""A thinking (judgment) step: its brief, the whole run in front of it, and looking a fact up instead of guessing.

    whole run    every result (its own inputs first), the user's answers in this run, the notes
    look_up      a read-only tool of this run, at most twice, then it decides with what it has
    brief        'criteria' and 'ask_if' from the planner reach the step
Whether a value is real (the file exists, the address can receive mail) is the tool's to check when it's used.
"""
from typing import Any

from atlas.domain.models import PlanNode, ToolResult
from atlas.services.executor import MAX_LOOKUPS
from atlas.services.planner import _tidy
from tests.unit.test_harness_guards import FIND, READ, WRITE, Tools, start, step

FOUND = ToolResult(ok=True, status=200, data={"matches": [{"path": "Docs/patent_draft_v1.docx"},
                                                          {"path": "Docs/patent_draft_v2.docx"}]})


def pick(script: list[dict[str, Any]], **judge: Any):  # type: ignore[no-untyped-def]
    nodes = [step("find", FIND, args={"q": "patent"}),
             PlanNode(id="pick", type="judgment", deps=["find"], intent="pick the draft", returns=["path:string"], **judge)]
    return start(nodes, {"judgment": script, "answer": {"reply": "ok"}}, Tools({FIND.name: FOUND}),
                 menu=[FIND.name, READ.name, WRITE.name])


# ---------------------------------------------------------------- the whole run
async def test_a_thinking_step_sees_the_whole_run_and_what_the_user_said():
    nodes = [step("other", READ, args={"q": "x"}), step("find", FIND, args={"q": "patent"}),
             PlanNode(id="pick", type="judgment", deps=["find"], intent="pick the draft")]
    ex, ctx, llm, _, _, run = start(nodes, {"judgment": {"result": {"path": "x"}, "next": "continue"},
                                            "answer": {"reply": "ok"}}, Tools({FIND.name: FOUND}))
    run.said.append({"step": "earlier", "question": "Which version?", "answer": "the newest"})
    await ex.advance(run, ctx)
    told = llm.log[0]["user"]
    assert "The whole run" in told and "- other [tool]" in told and "the newest" in told
    assert told.index("result of find") < told.index("result of other")       # its own inputs first


# ---------------------------------------------------------------- look_up
async def test_a_missing_fact_is_looked_up_with_a_read_only_tool_not_guessed():
    nodes = [PlanNode(id="j", type="judgment", intent="Sam's email", returns=["to:string"])]
    script = [{"result": {}, "next": "look_up", "look_up": {"tool": READ.name, "args": {"q": "Sam"}}},
              {"result": {"to": "sam@x.io"}, "next": "continue"}]
    tools = Tools({READ.name: ToolResult(ok=True, status=200, data={"text": "Sam <sam@x.io>"})})
    ex, ctx, llm, tools, _, run = start(nodes, {"judgment": script, "answer": {"reply": "ok"}}, tools)
    run = await ex.advance(run, ctx)
    assert tools.calls == [(READ.name, {"q": "Sam"})] and run.outputs["j"] == {"to": "sam@x.io"}
    assert "Look-up tools" in llm.log[0]["user"] and "look-up 1" in llm.log[1]["user"]


async def test_a_look_up_can_not_change_anything_and_stops_after_two():
    nodes = [PlanNode(id="j", type="judgment", intent="x")]
    write = {"result": {}, "next": "look_up", "look_up": {"tool": WRITE.name, "args": {"path": "x"}}}
    read = {"result": {}, "next": "look_up", "look_up": {"tool": READ.name, "args": {"q": "again"}}}
    ex, ctx, llm, tools, _, run = start(nodes, {"judgment": [write, read, read], "answer": {"reply": "ok"}})
    run = await ex.advance(run, ctx)
    assert [n for n, _ in tools.calls] == [READ.name] * (MAX_LOOKUPS - 1)        # never the write
    assert "not available" in llm.log[1]["user"] and "Look-up tools" not in llm.log[2]["user"]


# ---------------------------------------------------------------- the brief
async def test_the_planner_brief_reaches_the_step():
    ex, ctx, llm, _, _, run = pick([{"result": {"path": "Docs/patent_draft_v2.docx"}, "next": "continue"}],
                                   criteria="the newest version", ask_if="two look equally new")
    await ex.advance(run, ctx)
    assert "How to judge: the newest version" in llm.log[0]["user"] and "Ask the user when: two look" in llm.log[0]["user"]


def test_a_filler_brief_means_nothing():
    node = _tidy({"id": "j", "type": "judgment", "criteria": "none", "ask_if": None})
    assert node["criteria"] == "" and node["ask_if"] == ""

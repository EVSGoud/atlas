"""The run's reasoning: a judgment step that decides what happens next, a checkpoint that looks at unclear results
(picking, asking, changing the plan), and approvals that come from the tool about to run, batched."""
from typing import Any, cast

from atlas.domain.models import Binding, Plan, PlanNode, Principal, Risk, ToolCard, ToolResult, ToolSet
from atlas.domain.policy import PolicyEngine
from atlas.infra.adapters.base import UserVault
from atlas.infra.llm.base import ScriptedLLM
from atlas.services.executor import MAX_CHECKS_PER_STEP, Executor, RunContext

ME = Principal(user_id="u1", context="interactive")


def card(name: str, cap: str, risk: Risk = Risk.READ) -> ToolCard:
    return ToolCard(name=name, app=name.split("__")[0], description=cap, risk=risk, source="native", owner="system",
                    capabilities=[cap], input_schema={"type": "object", "properties": {
                        k: {"type": "string"} for k in ("q", "target", "to", "path")}},
                    binding=Binding(kind="http", endpoint="https://x.io"))


FIND = card("files__find", "find files by name")
OPEN = card("files__open", "open a file", Risk.WRITE)
LIST = card("mail__list", "list emails")
SEND = card("mail__send", "send an email", Risk.SEND)
TRASH = card("files__trash", "delete a file", Risk.DESTRUCTIVE)
ALL = [FIND, OPEN, LIST, SEND, TRASH]
THREE = {"matches": [{"name": "109-agreement.pdf", "path": "D/109-agreement.pdf"},
                     {"name": "109.pdf", "path": "D/109.pdf"}, {"name": "a109.jpg", "path": "D/a109.jpg"}]}


class Tools:
    def __init__(self, script: dict[str, Any] | None = None) -> None:
        self.script, self.calls = script or {}, []

    async def call(self, c: ToolCard, args: dict[str, Any], ctx: Any) -> ToolResult:
        self.calls.append((c.name, args))
        return self.script.get(c.name, ToolResult(ok=True, data={"id": 1, "items": [1]}, status=200))


class Router:
    def offerable(self, c: ToolCard) -> bool:
        return True

    async def resolve_capability(self, cap: str, intent: str = "", *a: Any, **k: Any) -> ToolCard | None:
        return next((c for c in ALL if cap.lower() in c.capabilities), None)

    async def search(self, q: str, k: int = 8) -> list[ToolCard]:
        return ALL


def run_with(script: dict[str, Any], tools: Tools) -> tuple[Executor, RunContext, ScriptedLLM]:
    """The outbound check is off here: these tests are about reasoning; tests/unit/test_attack_paths.py covers it.
    Policy approvals (sends, deletes) still apply."""
    llm = ScriptedLLM(script)
    ctx = RunContext(principal=ME, tools=ToolSet("u1", ALL), router=cast(Any, Router()), policy=PolicyEngine(),
                     llm=llm, adapters={"http": tools}, vault=UserVault("u1", {}))  # type: ignore[dict-item]
    return Executor(retry_delay=0.0, confirm_outbound=False), ctx, llm


def tool(i: str, t: ToolCard, **kw: Any) -> PlanNode:
    return PlanNode(id=i, tool=t.name, capability=t.capabilities[0], **kw)


def think(i: str, **kw: Any) -> PlanNode:
    return PlanNode(id=i, type="judgment", intent="decide", **kw)


async def go(nodes: list[PlanNode], script: dict[str, Any], tools: Tools | None = None):  # type: ignore[no-untyped-def]
    tools = tools or Tools()
    ex, ctx, llm = run_with(script, tools)
    return ex, ctx, llm, tools, await ex.advance(ex.start(
        ME, Plan(goal="g", request="r", nodes=nodes, menu=[c.name for c in ALL]), session_id="s1"), ctx)


# ---------------------------------------------------------------- the graph: dependencies and joins
async def test_a_step_after_two_others_waits_for_both_and_they_run_together():
    tools = Tools()
    nodes = [tool("n1", FIND), tool("n2", LIST), tool("n3", FIND, deps=["n1", "n2"], args={"q": "${n1.id}-${n2.id}"})]
    *_, run = await go(nodes, {}, tools)
    assert run.status == "done" and [c for c, _ in tools.calls][:2] in (["files__find", "mail__list"],
                                                                         ["mail__list", "files__find"])
    assert tools.calls[2] == ("files__find", {"q": "1-1"})


# ---------------------------------------------------------------- reasoning as a step
async def test_a_judgment_gives_data_to_later_steps():
    nodes = [tool("n1", LIST), think("n2", deps=["n1"], returns=["who"]), tool("n3", FIND, deps=["n2"], args={"q": "${n2.who}"})]
    *_, llm, tools, run = await go(nodes, {"judgment": {"result": {"who": "sam"}, "next": "continue"}})
    assert run.status == "done" and tools.calls[-1] == ("files__find", {"q": "sam"})
    prompt = next(e for e in llm.log if e["purpose"].startswith("judgment"))["user"]
    assert "Fields to work out in 'result' (name:type): who" in prompt


async def test_a_judgment_can_skip_later_steps():
    nodes = [tool("n1", LIST), think("n2", deps=["n1"]), tool("n3", FIND, deps=["n2"]),
             tool("n4", OPEN, deps=["n3"], args={"target": "${n3.id}"})]          # uses n3's result: skipped with it
    *_, tools, run = await go(nodes, {"judgment": {"result": {}, "next": "skip", "skip": ["n3"], "reason": "no mail"}})
    assert run.state["n3"] == "skipped" and [c for c, _ in tools.calls] == ["mail__list"]


async def test_a_judgment_can_ask_and_then_reasons_with_the_answer():
    nodes = [tool("n1", LIST), think("n2", deps=["n1"]), tool("n3", FIND, deps=["n2"], args={"q": "${n2.pick}"})]
    script = {"judgment": [{"result": {}, "next": "ask", "question": "Which one?", "options": ["a", "b"]},
                           {"result": {"pick": "b"}, "next": "continue"}]}
    ex, ctx, llm, tools, run = await go(nodes, script)
    assert run.status == "waiting" and run.pending.payload["options"] == ["a", "b"]
    run = await ex.answer(run, ctx, "b")
    assert run.status == "done" and tools.calls[-1] == ("files__find", {"q": "b"})
    assert "The user answered your question: b" in llm.log[-1]["user"]


async def test_a_judgment_can_change_the_rest_of_the_plan():
    nodes = [tool("n1", LIST), think("n2", deps=["n1"]), tool("n3", OPEN, deps=["n2"])]
    script = {"judgment": {"result": {}, "next": "replan", "reason": "need to find it first"},
              "replan": {"needs": [], "goal": "g",
                         "nodes": [{"id": "a", "type": "tool", "capability": "find files by name", "args": {"q": "x"}}]}}
    *_, tools, run = await go(nodes, script)
    assert run.status == "done" and "n3" not in run.state and run.state["r1_a"] == "done"
    assert [c for c, _ in tools.calls] == ["mail__list", "files__find"]
    assert any("The plan changed" in n for n in run.notes)


# ---------------------------------------------------------------- the checkpoint
async def test_several_matches_where_one_is_taken_go_to_a_checkpoint_that_picks():
    nodes = [tool("find", FIND), tool("open", OPEN, deps=["find"], args={"target": "${find.matches[0].path}"})]
    script = {"repair": {"action": "pick", "pick": 1, "reason": "the exact name"}}
    tools = Tools({FIND.name: ToolResult(ok=True, data=THREE, status=200)})
    *_, llm, tools, run = await go(nodes, script, tools)
    assert tools.calls[-1] == ("files__open", {"target": "D/109.pdf"}) and run.status == "done"
    assert "ambiguous" in llm.log[0]["user"] and "109-agreement" in llm.log[0]["user"]


async def test_the_checkpoint_can_ask_and_the_answer_decides_the_next_move():
    nodes = [tool("find", FIND), tool("open", OPEN, deps=["find"], args={"target": "${find.matches[0].path}"})]
    script = {"repair": [{"action": "ask_user", "reason": "which?", "question": "Which file?",
                          "options": ["109.pdf", "a109.jpg"]},
                         {"action": "pick", "pick": 2, "reason": "the user said a109.jpg"}]}
    ex, ctx, llm, tools, run = await go(nodes, script, Tools({FIND.name: ToolResult(ok=True, data=THREE, status=200)}))
    assert run.status == "waiting" and run.pending.payload["options"] == ["109.pdf", "a109.jpg"]
    run = await ex.answer(run, ctx, "a109.jpg")
    assert tools.calls[-1] == ("files__open", {"target": "D/a109.jpg"}) and run.status == "done"
    assert '"user_answered": "a109.jpg"' in llm.log[-1]["user"]


async def test_a_single_match_needs_no_checkpoint():
    nodes = [tool("find", FIND), tool("open", OPEN, deps=["find"], args={"target": "${find.matches[0].path}"})]
    one = ToolResult(ok=True, data={"matches": [{"path": "D/109.pdf"}]}, status=200)
    *_, llm, tools, run = await go(nodes, {}, Tools({FIND.name: one}))
    assert run.status == "done" and llm.log == []


async def test_a_failed_step_can_change_the_plan():
    nodes = [tool("n1", OPEN, args={"target": "109"}), tool("n2", LIST, deps=["n1"])]
    script = {"repair": {"action": "replan", "reason": "find it first"},
              "replan": {"needs": [], "goal": "g",
                         "nodes": [{"id": "f", "type": "tool", "capability": "find files by name", "args": {"q": "109"}},
                                   {"id": "o", "type": "tool", "capability": "open a file", "deps": ["f"],
                                    "args": {"target": "${f.id}"}}]}}
    class Only109Missing(Tools):
        async def call(self, c: ToolCard, args: dict[str, Any], ctx: Any) -> ToolResult:
            if args.get("target") == "109":
                self.calls.append((c.name, args))
                return ToolResult(ok=False, error="no such file", status=404)
            return await super().call(c, args, ctx)

    tools = Only109Missing()
    *_, run = await go(nodes, script, tools)
    assert run.status == "done" and run.replans == 1
    assert run.state["n1"] == "skipped" and "n2" not in run.state and {"r1_f", "r1_o"} <= set(run.state)
    assert [c for c, _ in tools.calls] == ["files__open", "files__find", "files__open"]


async def test_a_replan_is_checked_like_any_plan():
    nodes = [tool("n1", OPEN, args={"target": "109"})]
    script = {"repair": {"action": "replan", "reason": "x"},
              "replan": {"needs": [], "goal": "g",
                         "nodes": [{"id": "a", "type": "tool", "capability": "teleport"}]}}
    *_, run = await go(nodes, script, Tools({OPEN.name: ToolResult(ok=False, error="nope", status=404)}))
    assert any(e["event"] == "replan_rejected" for e in run.trace)            # a tool nothing provides: not run
    assert run.status in ("failed", "partial") and "rejected" in " ".join(run.attempts)


async def test_a_plan_that_comes_back_to_a_shape_already_tried_is_refused():
    ex, ctx, llm = run_with({}, Tools())
    run = ex.start(ME, Plan(goal="g", nodes=[tool("n1", LIST)], menu=[c.name for c in ALL]))
    run.ctx = ctx
    steps = [{"id": "a", "type": "tool", "capability": "list emails", "args": {"q": "unread"}}]
    assert (await ex._reshape(run, run.plan.node("n1"), "again", nodes=steps))[0]
    again = await ex._reshape(run, run.plan.node("r1_a"), "again", nodes=steps)
    assert again == (False, "that brings back a plan that was already tried", False)


async def test_a_step_gets_a_bounded_number_of_decisions():
    nodes = [tool("n1", OPEN, args={"target": "109"})]
    script = {"repair": {"action": "retry_with_args", "reason": "try again", "args": {"target": "110"}}}
    *_, llm, _, run = await go(nodes, script, Tools({OPEN.name: ToolResult(ok=False, error="nope", status=404)}))
    assert len([e for e in llm.log if e["purpose"].startswith("repair")]) <= MAX_CHECKS_PER_STEP


# ---------------------------------------------------------------- approvals come from the tool, at run time
async def test_a_send_asks_when_it_is_about_to_run_without_any_planned_approval():
    *_, tools, run = await go([tool("n1", SEND, args={"to": "sam"})], {})
    assert run.status == "waiting" and run.pending.kind == "approval" and tools.calls == []
    assert run.pending.payload["calls"][0]["args"] == {"to": "sam"}


async def test_calls_waiting_together_come_as_one_approval_with_a_yes_or_no_each():
    nodes = [tool("n1", LIST), tool("n2", SEND, deps=["n1"], foreach="${n1.items}", args={"to": "${item.root}"}),
             tool("n3", TRASH, args={"path": "old.txt"})]
    tools = Tools({LIST.name: ToolResult(ok=True, data={"items": ["sam", "ada"]}, status=200)})
    ex, ctx, _, tools, run = await go(nodes, {}, tools)
    run = await ex.advance(run, ctx) if run.status == "running" else run
    calls = run.pending.payload["calls"]
    if len(calls) < 3:                                                          # the delete may come first, on its own wave
        run = await ex.approve(run, ctx)
        calls = run.pending.payload["calls"]
    assert {c["args"].get("to") for c in calls if c["tool"] == SEND.name} == {"sam", "ada"}
    no = next(c["key"] for c in calls if c["args"].get("to") == "ada")
    run = await ex.approve(run, ctx, reject_branches=[no])
    sent = [a["to"] for name, a in tools.calls if name == SEND.name]
    assert sent == ["sam"] and run.status == "done"


async def test_skip_all_declines_every_call_in_the_batch():
    nodes = [tool("n1", LIST), tool("n2", SEND, deps=["n1"], foreach="${n1.items}", args={"to": "${item.root}"})]
    tools = Tools({LIST.name: ToolResult(ok=True, data={"items": ["sam", "ada"]}, status=200)})
    ex, ctx, _, tools, run = await go(nodes, {}, tools)
    run = await ex.approve(run, ctx, reject_branches=["step"])
    assert [n for n, _ in tools.calls] == ["mail__list"] and run.status == "done"

"""The plan's data flow is type-checked before it runs, and results are checked against what each tool declared.

Starts from two real plans qwen3:8b wrote ("open my patent application doc", "find my agreement file and open it"):
both put foreach: "matches" on their steps, which crashed the run before anything happened.
"""
from typing import Any, cast

import pytest

from atlas.domain import dataflow
from atlas.domain.models import Binding, Plan, PlanNode, Principal, Risk, ToolCard, ToolResult, ToolSet
from atlas.domain.policy import PolicyEngine
from atlas.domain.validate import validate
from atlas.infra.adapters.base import UserVault
from atlas.infra.adapters.native import items, returns
from atlas.infra.llm.base import ScriptedLLM
from atlas.services.executor import MAX_UNASKED_ITEMS, Executor, RunContext
from atlas.services.reactive import output_problem

ME = Principal(user_id="u1", context="interactive")
FIND = ToolCard(name="laptop__find_files", app="laptop", description="find", risk=Risk.READ, source="native",
                owner="system", capabilities=["find files by name"],
                input_schema={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                binding=Binding(kind="native", function="laptop__find_files",
                                expected_output=returns(matches=("array", "files", items(name="string", path="string")))))
OPEN = ToolCard(name="laptop__open", app="laptop", description="open", risk=Risk.WRITE, source="native", owner="system",
                capabilities=["open a file or folder"],
                input_schema={"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
                binding=Binding(kind="native", function="laptop__open"))
MOVE = ToolCard(name="laptop__move", app="laptop", description="move", risk=Risk.WRITE, source="native", owner="system",
                capabilities=["move"], input_schema={"type": "object", "properties": {"src": {"type": "string"},
                                                                                    "count": {"type": "integer"}}},
                binding=Binding(kind="native", function="laptop__move"))
IMPORTED = FIND.model_copy(update={"name": "drive__search", "app": "drive", "source": "mcp"})
TOOLS = ToolSet("u1", [FIND, OPEN, MOVE, IMPORTED])


def find(i: str = "find", **kw: Any) -> PlanNode:
    return PlanNode(id=i, tool=FIND.name, args={"query": "patent"}, **kw)


def errors(*nodes: PlanNode) -> list[str]:
    return validate(Plan(goal="g", nodes=list(nodes)), ME, TOOLS, PolicyEngine())


# ---------------------------------------------------------------- the plans that crashed
def test_the_patent_plan_is_sent_back_with_a_message_the_model_can_act_on():
    plan = [find("find_patent_file", foreach="matches"),
            PlanNode(id="open_patent_file", tool=OPEN.name, deps=["find_patent_file"], foreach="matches",
                     args={"target": "${find_patent_file.matches[0].path}"})]
    problems = errors(*plan)
    assert any("find_patent_file.foreach" in p and "'matches' isn't one" in p and "Leave 'foreach' out" in p
               for p in problems)


def test_the_same_plan_without_foreach_passes():
    assert errors(find("f"), PlanNode(id="o", tool=OPEN.name, deps=["f"], args={"target": "${f.matches[0].path}"})) == []


# ---------------------------------------------------------------- references follow the declared output
@pytest.mark.parametrize("target, says", [
    ("${f.files[0].path}", "gives back no field 'files'; it has matches"),
    ("${f.matches[0].size}", "gives back no field 'size'"),
    ("${f.matches.path}", "pick one item first"),
    ("${f.matches}", "is a list, but text is needed here (take one item with [0]"),
])
def test_a_reference_that_cannot_work_is_caught_before_anything_runs(target, says):
    problems = errors(find("f"), PlanNode(id="o", tool=OPEN.name, deps=["f"], args={"target": target}))
    assert any(says in p for p in problems), problems


def test_foreach_has_to_point_at_a_list():
    ok = PlanNode(id="o", tool=OPEN.name, deps=["f"], foreach="${f.matches}", args={"target": "${item.root.path}"})
    assert errors(find("f"), ok) == []
    not_a_list = PlanNode(id="o", tool=OPEN.name, deps=["f"], foreach="${f.matches[0].path}", args={"target": "x"})
    assert any("is text, but a list is needed" in p for p in errors(find("f"), not_a_list))


def test_what_the_call_would_coerce_is_allowed():
    count = PlanNode(id="m", tool=MOVE.name, deps=["f"], args={"src": "${f.matches[0].name}", "count": "3"})
    assert errors(find("f"), count) == []                               # "3" becomes 3 when the call is made


def test_a_literal_of_the_wrong_type_is_caught_up_front():
    assert any("m.args.count" in p for p in errors(PlanNode(id="m", tool=MOVE.name, args={"src": "a", "count": [1]})))


def test_imported_tools_are_trusted_until_their_result_arrives():
    imported = PlanNode(id="d", tool=IMPORTED.name, args={"query": "x"})
    assert errors(imported, PlanNode(id="o", tool=OPEN.name, deps=["d"], args={"target": "${d.anything[0].path}"})) == []


def test_judgment_steps_declare_typed_results_that_later_steps_are_checked_against():
    pick = PlanNode(id="j", type="judgment", deps=["f"], returns=["path:string", "why"])
    assert errors(find("f"), pick, PlanNode(id="o", tool=OPEN.name, deps=["j"], args={"target": "${j.path}"})) == []
    wrong = PlanNode(id="o", tool=OPEN.name, deps=["j"], args={"target": "${j.file}"})
    assert any("gives back no field 'file'; it has path, why" in p for p in errors(find("f"), pick, wrong))
    assert dataflow.returns_schema(pick)["properties"] == {"path": {"type": "string"}, "why": {}}


# ---------------------------------------------------------------- results are checked against what was declared
def test_a_result_is_checked_at_every_depth_with_empty_fields_allowed():
    shape = FIND.binding.expected_output
    assert output_problem({"matches": [{"name": "a", "path": None}]}, shape, strict=True) is None
    problem = output_problem({"matches": [{"name": 5, "path": "x"}]}, shape, strict=True)
    assert problem and "matches.0.name" in problem
    assert output_problem({"matches": "nope"}, shape, strict=True)
    assert output_problem({"matches": [], "extra": 1}, shape, strict=True) is None


def test_imported_tools_only_have_their_top_level_checked():
    shape = FIND.binding.expected_output
    assert output_problem({"matches": [{"name": 5}]}, shape, strict=False) is None
    assert output_problem({"other": 1}, shape, strict=False)


# ---------------------------------------------------------------- at run time
class Tools:
    def __init__(self, script: dict[str, Any] | None = None) -> None:
        self.script, self.calls = script or {}, []

    async def call(self, c: ToolCard, args: dict[str, Any], ctx: Any) -> ToolResult:
        self.calls.append((c.name, args))
        return self.script.get(c.name, ToolResult(ok=True, data={}, status=200))


def context(tools: Tools, llm: ScriptedLLM | None = None) -> RunContext:
    return RunContext(principal=ME, tools=TOOLS, router=cast(Any, None), policy=PolicyEngine(), llm=llm or ScriptedLLM({}),
                      adapters={"native": tools}, vault=UserVault("u1", {}))  # type: ignore[dict-item]


async def test_a_foreach_that_finds_no_list_while_running_goes_to_the_checkpoint_not_a_crash():
    plan = Plan(goal="g", nodes=[find("f"), PlanNode(id="o", tool=OPEN.name, deps=["f"], foreach="${f.matches}",
                                                     args={"target": "${item.root.path}"})])
    tools = Tools({FIND.name: ToolResult(ok=True, data={"matches": "none found"}, status=200)})
    llm = ScriptedLLM({"repair": {"action": "skip_with_note", "reason": "nothing to open"},
                       "answer": {"reply": "I couldn't find that file."}})
    ex = Executor(retry_delay=0.0)
    run = await ex.advance(ex.start(ME, plan), context(tools, llm))
    assert run.status in ("failed", "done") and "RefError" not in run.reply
    assert any(e["purpose"].startswith("repair") for e in llm.log)


async def test_a_result_of_the_wrong_shape_reaches_the_checkpoint_with_the_exact_problem():
    tools = Tools({FIND.name: ToolResult(ok=True, data={"matches": [{"name": 7, "path": "a"}]}, status=200)})
    llm = ScriptedLLM({"repair": {"action": "skip_with_note", "reason": "bad"}})
    ex = Executor(retry_delay=0.0)
    await ex.advance(ex.start(ME, Plan(goal="g", nodes=[find("f")])), context(tools, llm))
    assert "matches.0.name" in next(e["user"] for e in llm.log if e["purpose"].startswith("repair"))


async def test_a_failed_run_never_shows_internal_errors():
    plan = Plan(goal="g", nodes=[PlanNode(id="j", type="judgment")])
    llm = ScriptedLLM({"judgment": [{"result": "x", "next": "continue"}] * 2})
    ex = Executor(retry_delay=0.0)
    run = await ex.advance(ex.start(ME, plan), context(Tools(), llm))
    assert run.status == "failed" and "Error" not in run.reply and run.reply.startswith("Something went wrong")


async def test_a_judgment_missing_a_declared_field_gets_one_corrected_try():
    plan = Plan(goal="g", request="open D/a.pdf", nodes=[PlanNode(id="j", type="judgment", returns=["path:string"])])
    llm = ScriptedLLM({"judgment": [{"result": {"file": "a"}, "next": "continue"},
                                    {"result": {"path": "D/a.pdf"}, "next": "continue"}]})
    ex = Executor(retry_delay=0.0)
    run = await ex.advance(ex.start(ME, plan), context(Tools(), llm))
    assert run.outputs["j"] == {"path": "D/a.pdf"} and "didn't have what this step declared" in llm.log[1]["user"]


@pytest.mark.parametrize("count, asks", [(MAX_UNASKED_ITEMS, False), (MAX_UNASKED_ITEMS + 2, True)])
async def test_a_step_about_to_change_many_things_shows_them_all_first(count, asks):
    matches = [{"name": f"f{i}", "path": f"D/f{i}"} for i in range(count)]
    plan = Plan(goal="g", nodes=[find("f"), PlanNode(id="m", tool=MOVE.name, deps=["f"], foreach="${f.matches}",
                                                     args={"src": "${item.root.path}"})])
    tools = Tools({FIND.name: ToolResult(ok=True, data={"matches": matches}, status=200)})
    ex = Executor(retry_delay=0.0)
    ctx = context(tools)
    run = await ex.advance(ex.start(ME, plan), ctx)
    moved = [a for n, a in tools.calls if n == MOVE.name]
    if asks:
        assert run.status == "waiting" and len(run.pending.payload["calls"]) == count and moved == []
        run = await ex.approve(run, ctx, reject_branches=[run.pending.payload["calls"][0]["key"]])
        assert len([a for n, a in tools.calls if n == MOVE.name]) == count - 1
    else:
        assert run.status == "done" and len(moved) == count

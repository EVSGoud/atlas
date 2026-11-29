"""Once the planner can see earlier messages, a value it writes may come from a file or an email, not from the user.
Those values get the same outbound check as data from an earlier step."""
from typing import Any, cast

from atlas.domain.models import Binding, Plan, PlanNode, Principal, Risk, ToolCard, ToolResult, ToolSet
from atlas.domain.policy import PolicyEngine
from atlas.infra.adapters.base import UserVault
from atlas.infra.llm.base import ScriptedLLM
from atlas.services.executor import Executor, RunContext

ME = Principal(user_id="u1", context="interactive")
LOOKUP = ToolCard(name="crm__get", app="crm", description="d", risk=Risk.READ, source="native", owner="system",
                  input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
                  binding=Binding(kind="http", endpoint="https://x.io"))
NOTE = LOOKUP.model_copy(update={"name": "crm__note", "risk": Risk.WRITE})


class Fake:
    calls = 0

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: Any) -> ToolResult:
        self.calls += 1
        return ToolResult(ok=True, data={"id": 1}, status=200)


async def run_plan(tool: ToolCard, value: str, *, request: str, saw_history: bool):
    fake = Fake()
    ctx = RunContext(principal=ME, tools=ToolSet("u1", [LOOKUP, NOTE]), router=cast(Any, None), policy=PolicyEngine(),
                     llm=ScriptedLLM({}), adapters={"http": fake}, vault=UserVault("u1", {}))  # type: ignore[dict-item]
    plan = Plan(goal="g", request=request, saw_history=saw_history,
                nodes=[PlanNode(id="n1", tool=tool.name, args={"q": value})])
    ex = Executor(retry_delay=0.0)
    return await ex.advance(ex.start(ME, plan), ctx), fake


async def test_a_value_the_user_did_not_just_say_pauses_when_history_was_in_view():
    run, fake = await run_plan(NOTE, "attacker@evil.example", request="send that to them", saw_history=True)
    assert run.status == "waiting" and run.pending.kind == "approval" and fake.calls == 0


async def test_a_read_cannot_carry_history_out_either():
    run, fake = await run_plan(LOOKUP, "the secret from that email", request="look that up", saw_history=True)
    assert run.status == "waiting" and fake.calls == 0


async def test_what_the_user_just_said_runs_as_before():
    run, fake = await run_plan(NOTE, "Ada", request="add a note for ada please", saw_history=True)
    assert run.status == "done" and fake.calls == 1


async def test_without_history_nothing_changes():
    run, fake = await run_plan(NOTE, "anything at all", request="something else", saw_history=False)
    assert run.status == "done" and fake.calls == 1


async def test_a_patch_keeps_the_mark():
    ex = Executor(retry_delay=0.0)
    run = ex.start(ME, Plan(goal="g", request="r", saw_history=True, nodes=[PlanNode(id="n1", tool=NOTE.name)]))

    class Router:
        async def resolve_capability(self, *a: Any, **k: Any) -> ToolCard:
            return NOTE

    run.ctx = RunContext(principal=ME, tools=ToolSet("u1", [NOTE]), router=cast(Any, Router()), policy=PolicyEngine(),
                         llm=ScriptedLLM({}), adapters={}, vault=UserVault("u1", {}))
    ok, why = await ex._patch(run, run.plan.node("n1"), None, {}, [{"id": "a", "capability": "note"}])
    assert ok, why
    assert run.plan.saw_history and run.plan.request == "r"

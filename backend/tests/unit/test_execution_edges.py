"""Edges of execution: a grant covers one destination, HTTP tools are checked at every hop and capped, what wasn't
done is always said, a step over many items counts item by item, and numbers from chat history count as outside data."""
from typing import Any, cast

import httpx
import pytest

from atlas.domain.models import Binding, Plan, PlanNode, Principal, Risk, ToolCard, ToolResult, ToolSet
from atlas.domain.policy import PolicyEngine, destination
from atlas.infra.adapters.base import CallContext, UserVault
from atlas.infra.adapters.http import MAX_RESPONSE_BYTES, HttpAdapter
from atlas.infra.llm.base import ScriptedLLM
from atlas.services.executor import Executor, RunContext

ME = Principal(user_id="u1", context="interactive")
ARGS = {"type": "object", "properties": {"to": {"type": "string"}, "q": {"type": "string"}, "amount": {"type": "number"}}}
MAIL = ToolCard(name="mail__send", app="mail", description="send", risk=Risk.SEND, source="native", owner="system",
                capabilities=["send"], input_schema=ARGS, binding=Binding(kind="http", endpoint="https://x.io"))
NOTE = ToolCard(name="crm__note", app="crm", description="note", risk=Risk.WRITE, source="native", owner="system",
                capabilities=["note"], input_schema=ARGS, binding=Binding(kind="http", endpoint="https://x.io"))
LIST = ToolCard(name="crm__list", app="crm", description="list", risk=Risk.READ, source="native", owner="system",
                capabilities=["list"], input_schema=ARGS, binding=Binding(kind="http", endpoint="https://x.io"))


class Tools:
    def __init__(self, script: dict[str, Any] | None = None) -> None:
        self.script, self.calls = script or {}, []

    async def call(self, c: ToolCard, args: dict[str, Any], ctx: Any) -> ToolResult:
        self.calls.append((c.name, args))
        res = self.script.get(c.name, ToolResult(ok=True, data={"id": 1, "items": ["a", "b", "c"]}, status=200))
        return res(args) if callable(res) else res


def context(tools: Tools, llm: ScriptedLLM | None = None) -> RunContext:
    return RunContext(principal=ME, tools=ToolSet("u1", [MAIL, NOTE, LIST]), router=cast(Any, None), policy=PolicyEngine(),
                      llm=llm or ScriptedLLM({}), adapters={"http": tools}, vault=UserVault("u1", {}))  # type: ignore[dict-item]


# ---------------------------------------------------------------- "Allow for this chat" covers one destination
async def test_allowing_an_email_to_sam_does_not_allow_one_to_anyone_else():
    tools, ex = Tools(), Executor(retry_delay=0.0)
    ctx = context(tools)
    to_sam = Plan(goal="g", nodes=[PlanNode(id="n1", tool=MAIL.name, args={"to": "sam@x.io"})])
    run = await ex.advance(ex.start(ME, to_sam, session_id="s1"), ctx)
    run = await ex.approve(run, ctx, grant="session")
    again = await ex.advance(ex.start(ME, to_sam, session_id="s1"), ctx)
    assert again.status == "done"                                       # same place: no question
    elsewhere = Plan(goal="g", nodes=[PlanNode(id="n1", tool=MAIL.name, args={"to": "evil@x.io"})])
    other = await ex.advance(ex.start(ME, elsewhere, session_id="s1"), ctx)
    assert other.status == "waiting" and [a["to"] for _, a in tools.calls] == ["sam@x.io", "sam@x.io"]


def test_a_destination_is_where_a_call_goes_not_what_it_says():
    assert destination({"to": "Sam@x.io", "body": "hi"}) == destination({"to": "sam@x.io ", "body": "bye"})
    assert destination({"to": "a"}) != destination({"to": "b"}) and destination({"body": "x"}).startswith("x")
    pe = PolicyEngine()
    pe.grant("u1", "t", "session", "s1", {"body": "x"})                 # nothing place-like: only this exact call
    assert pe.granted("u1", "t", "s1", {"body": "x"}) and not pe.granted("u1", "t", "s1", {"to": "anyone"})


# ---------------------------------------------------------------- HTTP: every hop checked, credentials kept home
def adapter(handler: Any, *, allow_private: bool) -> HttpAdapter:
    return HttpAdapter(httpx.AsyncClient(transport=httpx.MockTransport(handler)), allow_private=allow_private)


def tool(endpoint: str, method: str = "GET", auth: str | None = None) -> ToolCard:
    return ToolCard(name="web__get", app="web", description="d", risk=Risk.READ, source="native", owner="system",
                    binding=Binding(kind="http", endpoint=endpoint, method=method, auth_ref=auth))


def call_ctx(secret: str | None = None) -> CallContext:
    return CallContext(principal=ME, vault=UserVault("u1", {"web": secret} if secret else {}))


async def test_a_redirect_into_a_private_network_is_refused_at_call_time():
    seen = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(str(r.url))
        return httpx.Response(302, headers={"location": "https://10.0.0.5/admin"})

    res = await adapter(handler, allow_private=False).call(tool("https://93.184.216.34/report"), {}, call_ctx())
    assert not res.ok and res.status == 403 and "blocked address 10.0.0.5" in res.error
    assert seen == ["https://93.184.216.34/report"]                    # the private address was never asked


async def test_an_address_that_turned_private_is_refused_too():
    res = await adapter(lambda r: httpx.Response(200), allow_private=False).call(
        tool("https://169.254.169.254/latest/meta-data"), {}, call_ctx())
    assert not res.ok and res.status == 403


async def test_a_credential_is_not_carried_to_another_host():
    sent: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        sent.append(r)
        if r.url.host == "a.example":
            return httpx.Response(302, headers={"location": "https://b.example/next"})
        return httpx.Response(200, json={"ok": True})

    res = await adapter(handler, allow_private=True).call(tool("https://a.example/start", auth="web"), {}, call_ctx("tok123"))
    assert res.ok and "tok123" in sent[0].headers.get("authorization", "")
    assert "tok123" not in str(sent[1].headers)


async def test_a_303_turns_a_post_into_a_get_without_its_body():
    sent: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        sent.append(r)
        return httpx.Response(303, headers={"location": "/done"}) if r.url.path == "/post" else httpx.Response(200)

    await adapter(handler, allow_private=True).call(tool("https://a.example/post", "POST"), {"q": "x"}, call_ctx())
    assert [r.method for r in sent] == ["POST", "GET"] and sent[1].content == b""


async def test_redirect_loops_and_huge_answers_are_refused():
    loop = await adapter(lambda r: httpx.Response(302, headers={"location": "/again"}), allow_private=True).call(
        tool("https://a.example/x"), {}, call_ctx())
    assert not loop.ok and "redirects" in loop.error
    big = await adapter(lambda r: httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 10)), allow_private=True).call(
        tool("https://a.example/x"), {}, call_ctx())
    assert not big.ok and "bigger than" in big.error


# ---------------------------------------------------------------- the reply always says what wasn't done
async def test_what_was_not_done_is_stated_even_when_the_answer_forgets_it():
    plan = Plan(goal="g", nodes=[PlanNode(id="n1", tool=LIST.name)],
                needs=[{"outcome": "the list", "tool": LIST.name}], unsupported=[{"need": "email Sam", "why": ""}])
    llm = ScriptedLLM({"answer": {"reply": "All done, Sam has it!"}})
    ex = Executor(retry_delay=0.0)
    run = await ex.advance(ex.start(ME, plan), context(Tools(), llm))
    assert run.status == "partial" and "Not done: email Sam." in run.reply


async def test_a_step_over_many_items_is_done_only_for_the_items_that_worked():
    many = PlanNode(id="n2", tool=NOTE.name, deps=["n1"], foreach="${n1.items}", args={"q": "${item.root}"})
    plan = Plan(goal="g", nodes=[PlanNode(id="n1", tool=LIST.name), many],
                needs=[{"outcome": "notes added", "tool": NOTE.name}])
    fails_on_b = Tools({NOTE.name: lambda a: ToolResult(ok=a["q"] != "b", error="no", status=400, data={})})
    ex = Executor(retry_delay=0.0, confirm_outbound=False)
    run = await ex.advance(ex.start(ME, plan), context(fails_on_b, ScriptedLLM({"repair": {"action": "skip_with_note",
                                                                                            "reason": "x"}})))
    assert run.status == "partial" and any("notes added (done for 2 of 3)" in n for n in run.notes)


# ---------------------------------------------------------------- numbers from chat history count as outside data
@pytest.mark.parametrize("amount, asks", [(5000, True), (50, False)])
async def test_a_number_the_user_did_not_just_say_counts_as_outside_data(amount, asks):
    plan = Plan(goal="g", request="add a note for 50", saw_history=True,
                nodes=[PlanNode(id="n1", tool=NOTE.name, args={"amount": amount})])
    ex = Executor(retry_delay=0.0)
    run = await ex.advance(ex.start(ME, plan), context(Tools()))
    assert (run.status == "waiting") is asks

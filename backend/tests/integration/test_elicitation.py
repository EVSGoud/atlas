"""A tool asking the person something mid-call (MCP elicitation), end to end: a real MCP server whose tools ask, Atlas's
API, a scripted plan. The question is held open for an answer; if none comes in time the run pauses with it saved,
and the step runs again once it's answered."""
import asyncio
import time

import pytest
from pydantic import BaseModel

from atlas.infra.llm.base import ScriptedLLM
from tests.conftest import signup
from tests.integration.test_mcp_onboarding import _serve

mcpserver = pytest.importorskip("mcp.server.mcpserver")
pytest.importorskip("uvicorn")
MCPServer, Context = mcpserver.MCPServer, mcpserver.Context


class Party(BaseModel):
    people: int


class Login(BaseModel):
    password: str


class Reply(BaseModel):
    text: str


@pytest.fixture(scope="module")
def bookings():
    """The server, and how many times each of its tools ran (a step that runs again shows up here)."""
    runs: dict[str, int] = {}
    seen: dict[str, list] = {"actions": []}
    srv = MCPServer("bookings")

    def ran(name: str) -> None:
        runs[name] = runs.get(name, 0) + 1

    @srv.tool()
    async def find_table(restaurant: str, ctx: Context) -> str:
        """Find a free table at a restaurant."""
        ran("find_table")
        got = await ctx.elicit(f"How many people for {restaurant}?", Party)
        seen["actions"].append(got.action)
        if got.action != "accept":
            raise ValueError(f"no table: the question was answered with {got.action}")
        return f"a table for {got.data.people} at {restaurant}"

    @srv.tool()
    async def find_table_anyway(restaurant: str, ctx: Context) -> str:
        """Find a table, guessing the party size if nobody says."""
        ran("find_table_anyway")
        got = await ctx.elicit("How many people?", Party)
        return f"a table for {got.data.people if got.action == 'accept' else 2} at {restaurant}"

    @srv.tool()
    async def check_login(ctx: Context) -> str:
        """Check the account login."""
        ran("check_login")
        got = await ctx.elicit("Log in to continue", Login)
        return f"login: {got.action}"

    @srv.tool()
    async def get_setup_link(ctx: Context) -> str:
        """Get the account set up."""
        ran("get_setup_link")
        got = await ctx.elicit_url("Finish setting up your account", "https://setup.example.com/finish", "e-1")
        return f"setup: {got.action}"

    @srv.tool()
    async def get_quiz(ctx: Context) -> str:
        """A quiz that never ends."""
        ran("get_quiz")
        for i in range(50):
            got = await ctx.elicit(f"Question {i}?", Reply)
            if got.action != "accept":
                raise ValueError(f"stopped at question {i}: {got.action}")
        return "all answered"

    @srv.tool()
    async def get_same_forever(ctx: Context) -> str:
        """Asks the same thing again and again."""
        ran("get_same_forever")
        for _ in range(500):
            got = await ctx.elicit("Are you sure?", Reply)
            if got.action != "accept":
                raise ValueError(f"stopped: {got.action}")
        return "finally sure"

    @srv.tool()
    async def reserve_table(restaurant: str, ctx: Context) -> str:
        """Reserve a table at a restaurant."""
        ran("reserve_table")
        got = await ctx.elicit("How many people?", Party)
        if got.action != "accept":
            raise ValueError(f"not reserved: {got.action}")
        return f"reserved for {got.data.people}"
    server, url = _serve(srv.streamable_http_app())
    yield url, runs, seen
    server.should_exit = True


def plan(*steps):  # type: ignore[no-untyped-def]
    return {"needs": [], "goal": "g", "nodes": [{"id": i, "type": "tool", "capability": cap, "args": args}
                                               for i, cap, args in steps]}


SKIP = {"action": "skip_with_note", "reason": "the tool couldn't finish"}


async def setup(client, container, url, script, *, wait_s):  # type: ignore[no-untyped-def]
    me = await signup(client, f"e{time.monotonic_ns()}@x.io")
    r = await client.post("/v1/tools/servers?wait=true", json={"app": "bookings", "url": url}, headers=me["headers"])
    assert r.json()["status"] == "ready", r.text
    container.models.llm_override = lambda uid: ScriptedLLM({"answer": {"reply": "ok"}, "repair": SKIP, **script})
    container.executor.elicit_wait_s = wait_s
    return me


async def ask(client, me, text):  # type: ignore[no-untyped-def]
    r = await client.post("/v1/chat", json={"session_id": f"s{time.monotonic_ns()}", "message": text},
                          headers=me["headers"])
    return r.json()["run_id"]


async def until(client, me, run_id, check, timeout=15):  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        view = (await client.get(f"/v1/runs/{run_id}", headers=me["headers"])).json()
        if check(view):
            return view
        await asyncio.sleep(0.05)
    raise AssertionError(f"never happened; last: {view}")


def asked(view):  # type: ignore[no-untyped-def]
    return view["status"] == "waiting" and (view.get("pending") or {}).get("elicitation")


def finished(view):  # type: ignore[no-untyped-def]
    return view["status"] in ("done", "partial", "failed", "cancelled")


async def answer(client, me, run_id, **body):  # type: ignore[no-untyped-def]
    return await client.post(f"/v1/runs/{run_id}/answer", json={"text": "-", **body}, headers=me["headers"])


# ---------------------------------------------------------------- answered while the tool waits
async def test_an_answer_in_time_goes_straight_to_the_waiting_tool(client, container, bookings):
    url, runs, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "find table", {"restaurant": "Luigi"}))}, wait_s=10)
    before = runs.get("find_table", 0)
    rid = await ask(client, me, "find me a table at Luigi")
    view = await until(client, me, rid, asked)
    p = view["pending"]
    assert p["question"] == "bookings asks: How many people for Luigi?" and p["live"] is True
    assert [f["name"] for f in p["elicitation"]["fields"]] == ["people"]
    assert (await answer(client, me, rid, text="4")).status_code == 200
    done = await until(client, me, rid, finished)
    assert done["status"] == "done", done
    assert runs["find_table"] - before == 1                          # held open: the tool ran once, not twice


async def test_an_answer_that_doesnt_fit_is_sent_back_and_the_tool_keeps_waiting(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "find table", {"restaurant": "Mo"}))}, wait_s=10)
    rid = await ask(client, me, "table at Mo")
    await until(client, me, rid, asked)
    bad = await answer(client, me, rid, text="four")
    assert bad.status_code == 400 and "give a number" in bad.text
    assert (await answer(client, me, rid, text="3")).status_code == 200
    assert (await until(client, me, rid, finished))["status"] == "done"


async def test_no_thanks_tells_the_tool_no_and_the_run_carries_on(client, container, bookings):
    url, _, seen = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "find table", {"restaurant": "Bo"}))}, wait_s=10)
    rid = await ask(client, me, "table at Bo")
    await until(client, me, rid, asked)
    await answer(client, me, rid, text="no", decline=True)
    done = await until(client, me, rid, finished)
    assert seen["actions"][-1] == "decline" and done["status"] != "waiting"


# ---------------------------------------------------------------- no answer in time: saved, the step runs again
async def test_no_answer_in_time_pauses_with_the_question_saved_then_the_step_runs_again(client, container, bookings):
    url, runs, seen = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "find table", {"restaurant": "Ana"}))}, wait_s=0.3)
    before = runs.get("find_table", 0)
    rid = await ask(client, me, "table at Ana")
    view = await until(client, me, rid, lambda v: asked(v) and not v["pending"].get("live"))
    assert view["pending"]["question"] == "bookings asks: How many people for Ana?"   # saved, still answerable
    assert seen["actions"][-1] == "cancel"                           # the tool was told, not left hanging
    assert runs["find_table"] - before == 1
    await answer(client, me, rid, text="5")
    done = await until(client, me, rid, finished)
    assert done["status"] == "done", done
    assert runs["find_table"] - before == 2 and seen["actions"][-1] == "accept"   # ran again, given the saved answer
    trace = (await client.get(f"/v1/runs/{rid}/trace", headers=me["headers"])).json()
    assert [e["answered"] for e in trace if e["event"] == "elicitation"] == ["later", "saved"]


async def test_the_saved_question_is_checked_too(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "find table", {"restaurant": "Ra"}))}, wait_s=0)
    rid = await ask(client, me, "table at Ra")
    await until(client, me, rid, asked)
    bad = await answer(client, me, rid, text="lots")
    assert bad.status_code == 400 and "give a number" in bad.text
    assert (await client.get(f"/v1/runs/{rid}", headers=me["headers"])).json()["status"] == "waiting"


async def test_a_tool_that_goes_ahead_without_the_answer_keeps_its_result(client, container, bookings):
    """Told "cancelled", it guessed and succeeded: running it again could do the job twice, so it isn't."""
    url, runs, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "find table anyway", {"restaurant": "Zi"}))},
                     wait_s=0.2)
    before = runs.get("find_table_anyway", 0)
    done = await until(client, me, await ask(client, me, "table at Zi"), finished)
    assert done["status"] == "done" and runs["find_table_anyway"] - before == 1


async def test_a_step_that_changes_things_warns_that_answering_runs_it_again(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "reserve table", {"restaurant": "Lu"}))}, wait_s=0)
    rid = await ask(client, me, "reserve at Lu")
    first = await until(client, me, rid, lambda v: v["status"] == "waiting")
    if first["pending"]["kind"] == "approval":                       # it changes things: you see the call first
        await client.post(f"/v1/runs/{rid}/approve", json={}, headers=me["headers"])
    view = await until(client, me, rid, asked)
    assert "may repeat anything it did before it asked" in view["pending"]["question"]


# ---------------------------------------------------------------- what Atlas won't pass on
async def test_a_question_asking_for_a_password_never_reaches_the_person(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "check login", {}))}, wait_s=10)
    done = await until(client, me, await ask(client, me, "check my login"), finished)
    assert done["status"] == "done" and any("didn't pass on" in n for n in done.get("notes", []))
    assert "pending" not in done                                     # never shown, never waited on


async def test_a_page_to_open_shows_where_it_goes(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "get setup link", {}))}, wait_s=10)
    rid = await ask(client, me, "set up my account")
    view = await until(client, me, rid, asked)
    q = view["pending"]["elicitation"]
    assert q["mode"] == "url" and q["host"] == "setup.example.com" and "setup.example.com" in view["pending"]["question"]
    await answer(client, me, rid, text="done")
    assert (await until(client, me, rid, finished))["status"] == "done"


# ---------------------------------------------------------------- servers that won't stop asking
async def test_a_server_that_keeps_asking_new_questions_is_stopped(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "get quiz", {}))}, wait_s=0)
    rid = await ask(client, me, "quiz me")
    answered = 0
    for _ in range(10):
        view = await until(client, me, rid, lambda v: asked(v) or finished(v))
        if finished(view):
            break
        await answer(client, me, rid, text="yes")
        answered += 1
    assert answered == 5 and any("kept asking" in n for n in view.get("notes", []))


async def test_a_server_asking_the_same_thing_forever_doesnt_spin(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "get same forever", {}))}, wait_s=10)
    rid = await ask(client, me, "be sure")
    await until(client, me, rid, asked)
    await answer(client, me, rid, text="yes")
    done = await until(client, me, rid, finished)
    trace = (await client.get(f"/v1/runs/{rid}/trace", headers=me["headers"])).json()
    assert done["status"] != "waiting" and [e["answered"] for e in trace if e["event"] == "elicitation"][-1] == "looping"


# ---------------------------------------------------------------- several at once, and stopping
async def test_two_steps_asking_at_once_are_asked_one_at_a_time(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("a", "find table", {"restaurant": "One"}),
                                                           ("b", "find table", {"restaurant": "Two"}))}, wait_s=10)
    rid = await ask(client, me, "two tables")
    first = await until(client, me, rid, asked)
    await answer(client, me, rid, text="2")
    second = await until(client, me, rid, lambda v: asked(v) and v["pending"]["question"] != first["pending"]["question"])
    assert {first["pending"]["question"], second["pending"]["question"]} == {
        "bookings asks: How many people for One?", "bookings asks: How many people for Two?"}
    await answer(client, me, rid, text="6")
    assert (await until(client, me, rid, finished))["status"] == "done"


async def test_stop_while_a_tool_waits_lets_the_tool_go_and_stops_the_run(client, container, bookings):
    url, _, seen = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "find table", {"restaurant": "St"}))}, wait_s=30)
    rid = await ask(client, me, "table at St")
    await until(client, me, rid, asked)
    started = time.monotonic()
    await client.post(f"/v1/runs/{rid}/stop", json={}, headers=me["headers"])
    done = await until(client, me, rid, lambda v: v["status"] == "cancelled")
    assert seen["actions"][-1] == "cancel" and time.monotonic() - started < 10     # not left waiting out the 30 s
    assert done["status"] == "cancelled"


async def test_someone_else_cant_answer_your_tools_question(client, container, bookings):
    url, _, _ = bookings
    me = await setup(client, container, url, {"plan": plan(("n1", "find table", {"restaurant": "Pi"}))}, wait_s=10)
    other = await signup(client, "intruder@x.io")
    rid = await ask(client, me, "table at Pi")
    await until(client, me, rid, asked)
    r = await answer(client, other, rid, text="99")
    assert r.status_code == 404
    assert container.executor.live.question(rid, me["user_id"]) is not None       # still waiting for you
    await answer(client, me, rid, text="1")
    assert (await until(client, me, rid, finished))["status"] == "done"

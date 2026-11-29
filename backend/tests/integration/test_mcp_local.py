"""MCP servers that are programs on this computer (stdio): added only with the person's yes, kept running between
calls, given only the environment they're meant to have, and restarted after a crash."""
import asyncio
import os
import sys
from pathlib import Path

import pytest

from atlas.domain.models import Principal
from atlas.infra.adapters.base import CallContext, UserVault
from atlas.infra.adapters.mcp import McpAdapter
from atlas.infra.db.repositories import McpServerRepo, ToolRepo
from atlas.services.onboarding import server_of
from atlas.services.search.tool_index import card_from_row
from tests.conftest import signup

pytest.importorskip("mcp.server.mcpserver")
SERVER = [sys.executable, str(Path(__file__).with_name("stdio_server.py"))]


async def add(client, me, **body):  # type: ignore[no-untyped-def]
    return await client.post("/v1/tools/servers?wait=true", json={"app": "counter", **body}, headers=me["headers"])


async def call(container, me, server_id, tool, args=None):  # type: ignore[no-untyped-def]
    """Call one of the server's tools the way a run does."""
    async with container.db.session() as s:
        srv = server_of(await McpServerRepo(s, me["user_id"]).get(server_id), container.cipher)
        row = await ToolRepo(s).find(me["user_id"], f"counter__{tool}")
        card = card_from_row(row)
    adapter = McpAdapter([srv], local=container.local_mcp)
    return await adapter.call(card, args or {}, CallContext(principal=Principal(user_id=me["user_id"]),
                                                            vault=UserVault(me["user_id"], {})))


@pytest.fixture
async def me(client, container):  # type: ignore[no-untyped-def]
    yield await signup(client, "owner@x.io")                 # the first account is the computer's owner (admin)
    await container.local_mcp.close()


async def test_nothing_runs_without_the_persons_yes(client, me):
    r = await add(client, me, command=SERVER)
    assert r.status_code == 400 and "Atlas would run:" in r.text and "stdio_server.py" in r.text
    assert (await client.get("/v1/tools/servers", headers=me["headers"])).json() == []


async def test_a_local_server_is_added_and_stays_running_between_calls(client, container, me):
    r = await add(client, me, command=SERVER, approved=True)
    srv = r.json()
    assert srv["status"] == "ready" and srv["kind"] == "local", srv
    assert {"counter__bump", "counter__word"} <= set(srv["report"]["added"])
    first = await call(container, me, srv["id"], "bump")
    second = await call(container, me, srv["id"], "bump")
    assert first.data == {"count": 1} and second.data == {"count": 2}       # the same program: it kept its count
    assert container.local_mcp.running() == [srv["id"]]


async def test_it_gets_its_own_environment_and_none_of_atlass(client, container, me, monkeypatch):
    monkeypatch.setenv("ATLAS_SOMETHING_SECRET", "do-not-pass")
    srv = (await add(client, me, command=SERVER, env={"WORD": "pineapple"}, approved=True)).json()
    assert (await call(container, me, srv["id"], "word")).data == {"result": "pineapple"}     # as its schema says
    names = (await call(container, me, srv["id"], "environment")).data["result"]
    assert "WORD" in names and "ATLAS_SOMETHING_SECRET" not in names
    listed = (await client.get("/v1/tools/servers", headers=me["headers"])).json()[0]
    assert listed["env"] == ["WORD"] and "pineapple" not in str(listed)       # names shown, never values
    async with container.db.session() as s:
        assert "pineapple" not in (await McpServerRepo(s, me["user_id"]).get(srv["id"])).env_enc


async def test_a_crash_says_why_and_the_next_call_starts_it_again(client, container, me):
    srv = (await add(client, me, command=SERVER, approved=True)).json()
    await call(container, me, srv["id"], "bump")
    crashed = await call(container, me, srv["id"], "crash")
    assert not crashed.ok and crashed.status == 503 and "something went wrong" in crashed.error, crashed
    again = await call(container, me, srv["id"], "bump")
    assert again.ok and again.data == {"count": 1}                           # a fresh start


async def test_a_program_that_isnt_installed_says_so(client, me):
    srv = (await add(client, me, command=["no-such-program-atlas-test"], approved=True)).json()
    assert srv["status"] == "error" and "wasn't found" in srv["error"], srv


@pytest.mark.parametrize("command", [["uvx", "x & del /q C:\\"], ["npx", "a|b"], ["run\nsomething"]])
async def test_a_command_with_shell_characters_is_refused(client, me, command):
    r = await add(client, me, command=command, approved=True)
    assert r.status_code == 400 and "isn't allowed" in r.text


async def test_only_the_desktop_app_runs_programs(client, container, me, monkeypatch):
    monkeypatch.setattr(container.servers, "local", None)       # as a server others reach is built (no local programs)
    r = await add(client, me, command=SERVER, approved=True)
    assert r.status_code == 403 and "desktop app" in r.text


async def test_only_the_owner_can_add_a_program(client, me):
    other = await signup(client, "guest@x.io")                           # a second account isn't an admin
    r = await add(client, other, command=SERVER, approved=True)
    assert r.status_code == 403 and "owner" in r.text


async def call_asking(container, me, server_id, tool, answer):  # type: ignore[no-untyped-def]
    """A call whose questions go to `answer` (what a run's asker does), and the questions it was asked."""
    asked = []

    async def ask(q):  # type: ignore[no-untyped-def]
        asked.append(q)
        return answer
    async with container.db.session() as s:
        srv = server_of(await McpServerRepo(s, me["user_id"]).get(server_id), container.cipher)
        card = card_from_row(await ToolRepo(s).find(me["user_id"], f"counter__{tool}"))
    res = await McpAdapter([srv], local=container.local_mcp).call(card, {}, CallContext(
        principal=Principal(user_id=me["user_id"]), vault=UserVault(me["user_id"], {}), extra={"ask": ask}))
    return res, asked


async def test_a_program_on_this_computer_can_ask_the_person_something(client, container, me):
    srv = (await add(client, me, command=SERVER, approved=True)).json()
    res, asked = await call_asking(container, me, srv["id"], "greet", {"action": "accept", "content": {"name": "Ada"}})
    assert res.data == {"result": "hello Ada"} and asked[0]["message"] == "What's your name?"
    assert asked[0]["server"] == "counter"
    res = await call(container, me, srv["id"], "greet")                # a call that can't ask: the program hears no
    assert res.data == {"result": "no name: decline"}


async def test_with_two_calls_in_flight_a_programs_question_is_declined_not_guessed(client, container, me):
    """The program's connection is shared and its question doesn't say which call it's for."""
    srv = (await add(client, me, command=SERVER, approved=True)).json()
    yes = {"action": "accept", "content": {"name": "Ada"}}
    results = await asyncio.gather(call_asking(container, me, srv["id"], "greet_slowly", yes),
                                   call_asking(container, me, srv["id"], "greet_slowly", yes))
    outcomes = sorted(res.data["result"] for res, _ in results)
    # The first question comes while both calls are open: declined, and its call never sees it. Once that call ends,
    # the other may be the only one left when its own question comes, and then it's surely its own: passed on.
    assert outcomes[0] == "no name: decline", outcomes
    for res, asked in results:
        assert (res.data == {"result": "hello Ada"}) == (len(asked) == 1)        # asked only when it got its answer


async def test_removing_it_stops_the_program(client, container, me):
    srv = (await add(client, me, command=SERVER, approved=True)).json()
    assert container.local_mcp.running() == [srv["id"]]
    await client.delete(f"/v1/tools/servers/{srv['id']}", headers=me["headers"])
    assert container.local_mcp.running() == []
    assert os.path.exists(container.local_mcp.log_path(srv["id"]))       # its log stays, to look back at

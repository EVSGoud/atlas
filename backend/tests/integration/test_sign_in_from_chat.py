"""Asking for something from a server that hasn't been signed in to yet. A server like Notion's refuses even to list its
tools before sign-in, so nothing could plan with it: a request that names it waits for the sign-in instead, and is
planned once the server's tools have been read. End to end against a real MCP server with its own sign-in service."""
import asyncio
import time
from urllib.parse import urlparse

import httpx
import pytest

from atlas.infra.llm.base import ScriptedLLM
from tests.conftest import signup
from tests.integration.test_mcp_sign_in import SignInServer, _run, sign_in

pytest.importorskip("mcp.server.mcpserver")
pytest.importorskip("uvicorn")

PLAN = {"plan": {"needs": [], "goal": "search the notes",
                 "nodes": [{"id": "n1", "type": "tool", "capability": "search private notes", "args": {"query": "rent"}}]},
        "answer": {"reply": "No notes about rent."}}


@pytest.fixture
def notes():
    app, url = _run(SignInServer())
    yield app, url


async def add(client, me, url, app="notes"):  # type: ignore[no-untyped-def]
    r = await client.post("/v1/tools/servers?wait=true", json={"app": app, "url": url}, headers=me["headers"])
    assert r.json()["status"] == "needs_sign_in", r.text
    return r.json()


async def ask(client, me, text):  # type: ignore[no-untyped-def]
    r = await client.post("/v1/chat?wait=true", json={"session_id": f"s{time.monotonic_ns()}", "message": text},
                          headers=me["headers"])
    assert r.status_code == 200, r.text
    return r.json()


async def view(client, me, run_id):  # type: ignore[no-untyped-def]
    return (await client.get(f"/v1/runs/{run_id}", headers=me["headers"])).json()


async def until(client, me, run_id, statuses, timeout=15):  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = await view(client, me, run_id)
        if v["status"] in statuses:
            return v
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached {statuses}; last: {v}")


@pytest.fixture
def scripted(container):  # type: ignore[no-untyped-def]
    llm = ScriptedLLM(PLAN)
    container.models.llm_override = lambda uid: llm
    return llm


async def test_a_request_naming_a_server_waits_for_its_sign_in_then_carries_on(client, container, notes, scripted):
    app, url = notes
    me = await signup(client, "n@x.io")
    server = await add(client, me, url)
    run = await ask(client, me, "Search my notes for anything about rent")
    assert run["status"] == "waiting", run
    p = run["pending"]
    assert p["kind"] == "sign_in" and p["servers"] == [{"id": server["id"], "app": "notes"}]
    assert "notes needs you to sign in" in p["message"]
    assert scripted.calls == 0                                    # nothing planned with tools it can't see

    _, page = await sign_in(client, me, server["id"])
    assert "Atlas is reading its tools, then your request carries on" in page.text, page.text
    done = await until(client, me, run["run_id"], {"done", "partial", "failed"})
    assert done["status"] == "done", done
    assert [n["tool"] for n in done["plan"]] == ["notes__search_private_notes"]
    assert app.seen["mcp_auth"][-1] == "Bearer good-token"       # the call went out signed in


async def test_ive_signed_in_before_signing_in_says_so_and_stop_ends_it(client, notes, scripted):
    _, url = notes
    me = await signup(client, "early@x.io")
    await add(client, me, url)
    run = await ask(client, me, "search notes for rent")
    r = await client.post(f"/v1/runs/{run['run_id']}/answer", json={"text": "signed in"}, headers=me["headers"])
    assert r.status_code == 400 and "isn't signed in yet" in r.text
    assert (await view(client, me, run["run_id"]))["status"] == "waiting"
    r = await client.post(f"/v1/runs/{run['run_id']}/stop", headers=me["headers"])
    assert r.status_code == 200 and r.json()["status"] == "cancelled" and r.json()["reply"] == "Stopped. Nothing was done."
    # and the chat is free again
    assert (await client.post("/v1/chat", json={"session_id": run["session_id"], "message": "hello"},
                              headers=me["headers"])).status_code == 200


async def test_ive_signed_in_after_signing_in_elsewhere_plans_it(client, container, notes, scripted):
    """Signed in from the Servers screen instead of the button in the chat: the run goes ahead too."""
    _, url = notes
    me = await signup(client, "else@x.io")
    server = await add(client, me, url)
    run = await ask(client, me, "search notes for rent")
    container.assistant._after_tools_read = _ignore            # as if the automatic hand-over were missed
    await sign_in(client, me, server["id"])
    await container.queue.drain()
    assert (await view(client, me, run["run_id"]))["status"] == "waiting"
    r = await client.post(f"/v1/runs/{run['run_id']}/answer", json={"text": "signed in"}, headers=me["headers"])
    assert r.status_code == 200, r.text
    assert (await until(client, me, run["run_id"], {"done", "partial", "failed"}))["status"] == "done"


async def _ignore(*args):  # type: ignore[no-untyped-def]
    return None


async def test_the_chat_says_signed_in_at_once_while_the_tools_are_read(client, container, notes, scripted):
    """The sign-in arrives before the server's tools are read: the request says so straight away, not later."""
    _, url = notes
    me = await signup(client, "ack@x.io")
    server = await add(client, me, url)
    run = await ask(client, me, "search notes for rent")
    container.assistant._after_tools_read = _ignore            # hold it at "reading its tools"
    await sign_in(client, me, server["id"])
    p = (await view(client, me, run["run_id"]))["pending"]
    assert p["kind"] == "sign_in" and p["signed_in"] == [f"mcp-{server['id']}"]
    assert p["message"] == "Signed in to notes ✓. Reading its tools, then I'll carry on with your request."


async def test_two_servers_one_signed_in_says_which_is_left(client, scripted):
    (_, url_a), (_, url_b) = _run(SignInServer()), _run(SignInServer())
    me = await signup(client, "left@x.io")
    a = await add(client, me, url_a, "notes")
    await add(client, me, url_b, "diary")
    run = await ask(client, me, "compare my notes with my diary")
    await sign_in(client, me, a["id"])
    assert (await view(client, me, run["run_id"]))["pending"]["message"] == "Signed in to notes ✓. Now sign in to diary."


async def test_opening_the_sign_in_link_again_says_youre_already_signed_in(client, notes):
    _, url = notes
    me = await signup(client, "twice@x.io")
    server = await add(client, me, url)
    authorize = (await client.post(f"/v1/tools/servers/{server['id']}/sign-in", headers=me["headers"])).json()["sign_in_url"]
    async with httpx.AsyncClient() as browser:
        back = urlparse((await browser.get(authorize)).headers["location"])
    first = await client.get(f"{back.path}?{back.query}")
    again = await client.get(f"{back.path}?{back.query}")                # a reload, or the link pasted again
    assert first.status_code == 200 and "Signed in to notes" in first.text
    assert again.status_code == 400 and "already signed in to notes" in again.text
    assert "failed" not in again.text.lower()


async def test_a_request_waiting_on_two_servers_goes_ahead_only_when_both_are_signed_in(client, container, scripted):
    (_, url_a), (_, url_b) = _run(SignInServer()), _run(SignInServer())
    me = await signup(client, "two@x.io")
    a, b = await add(client, me, url_a, "notes"), await add(client, me, url_b, "diary")
    run = await ask(client, me, "compare my notes with my diary")
    assert {s["app"] for s in run["pending"]["servers"]} == {"notes", "diary"}
    await sign_in(client, me, a["id"])
    await container.queue.drain()
    assert (await view(client, me, run["run_id"]))["status"] == "waiting"     # diary still can't be seen
    await sign_in(client, me, b["id"])
    assert (await until(client, me, run["run_id"], {"done", "partial", "failed"}))["status"] in ("done", "partial")


async def test_a_request_that_doesnt_name_it_says_it_is_waiting_for_sign_in(client, container, notes):
    _, url = notes
    me = await signup(client, "unnamed@x.io")
    await add(client, me, url)
    container.models.llm_override = lambda uid: ScriptedLLM(
        {"plan": {"needs": [], "goal": "g", "nodes": [], "out_of_scope": "no tool can find the rent"}})
    run = await ask(client, me, "find what I wrote about the rent")
    assert run["status"] == "out_of_scope", run
    assert "You've added notes, but it needs you to sign in" in run["reply"] and "Tools → Servers" in run["reply"]


@pytest.mark.parametrize("text, waits", [("Search Notes for rent", True), ("what's in my private notes", True),
                                         ("are these notesy?", False), ("buy a notebook", False)])
async def test_only_a_request_that_names_the_server_waits(client, container, text, waits):
    _, url = _run(SignInServer())
    me = await signup(client, f"w{time.monotonic_ns()}@x.io")
    await add(client, me, url, app="notes")
    await add(client, me, _run(SignInServer())[1], app="private_notes")
    container.models.llm_override = lambda uid: ScriptedLLM(
        {"plan": {"needs": [], "goal": "g", "nodes": [], "out_of_scope": "nothing fits"}})
    run = await ask(client, me, text)
    assert (run["status"] == "waiting") is waits, run


async def test_someone_else_cant_stop_or_sign_in_for_your_waiting_request(client, notes, scripted):
    _, url = notes
    me, other = await signup(client, "mine@x.io"), await signup(client, "other@x.io")
    await add(client, me, url)
    run = await ask(client, me, "search notes for rent")
    for action in ("stop", "answer"):
        r = await client.post(f"/v1/runs/{run['run_id']}/{action}", json={"text": "x"}, headers=other["headers"])
        assert r.status_code == 404, r.text
    assert (await view(client, me, run["run_id"]))["status"] == "waiting"

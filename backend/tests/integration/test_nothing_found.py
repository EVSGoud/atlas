"""A search that finds nothing is an answer, not a failure: "Done: nothing found". A step that really failed, or was
turned down, still makes the run fail. End to end against a real MCP server and a scripted plan."""
import time

import pytest

from atlas.infra.llm.base import ScriptedLLM
from atlas.services.run.finish import _is_empty
from tests.conftest import signup
from tests.integration.test_mcp_onboarding import _serve

MCPServer = pytest.importorskip("mcp.server.mcpserver").MCPServer
pytest.importorskip("uvicorn")


@pytest.fixture(scope="module")
def pages_url():
    srv = MCPServer("pages")

    @srv.tool()
    def search_pages(query: str) -> dict:
        """Search the workspace for pages by title."""
        if query == "Shopping":
            return {"results": [{"id": "p1", "title": "Shopping"}], "type": "search"}
        return {"results": [], "type": "search", "notices": ["No results matched."]}

    @srv.tool()
    def fetch_page(id: str) -> dict:
        """Read one page by its id."""
        if id == "broken":
            raise ValueError("the page service is down")
        return {"id": id, "text": "milk, eggs"}
    server, url = _serve(srv.streamable_http_app())
    yield url
    server.should_exit = True


def plan(query: str, fetch_id: str = "${find.results[0].id}") -> dict:
    return {"needs": [{"outcome": "the page's contents", "tool": "fetch page"}], "goal": "read the page",
            "nodes": [{"id": "find", "type": "tool", "capability": "search pages", "args": {"query": query}},
                      {"id": "read", "type": "tool", "capability": "fetch page", "deps": ["find"],
                       "args": {"id": fetch_id}}]}


async def ask(client, container, url, the_plan, answer="ok"):  # type: ignore[no-untyped-def]
    me = await signup(client, f"nf{time.monotonic_ns()}@x.io")
    await client.put("/v1/preferences", json={"enrich": "off"}, headers=me["headers"])
    added = await client.post("/v1/tools/servers?wait=true", json={"app": "pages", "url": url}, headers=me["headers"])
    assert added.json()["status"] == "ready", added.text
    container.models.llm_override = lambda uid: ScriptedLLM({
        "plan": the_plan, "answer": {"reply": answer}, "repair": {"action": "skip_with_note", "reason": "nothing to read"},
        "judgment": {"decision": "skip", "reason": "nothing to read"}})
    async with container.db.session() as s:                 # reading tools: allowed without asking, for these tests
        from atlas.infra.db.repositories import PolicyRepo
        await PolicyRepo(s, me["user_id"]).add_rule({"tool": "pages__*", "effect": "allow"})
        await s.commit()
    r = await client.post("/v1/chat?wait=true", json={"session_id": f"s{time.monotonic_ns()}", "message": "read the page"},
                          headers=me["headers"])
    return r.json()


async def test_a_search_that_finds_nothing_is_done_not_failed(client, container, pages_url):
    run = await ask(client, container, pages_url, plan("Atlas test"), answer="There's no page called Atlas test.")
    assert run["status"] == "done", run
    assert any(n.startswith("Nothing found") for n in run["notes"]), run["notes"]
    assert not any(n.startswith("Not done") for n in run["notes"])
    assert run["reply"].startswith("There's no page called Atlas test.") and "Not done" not in run["reply"]


async def test_a_page_that_is_found_is_read(client, container, pages_url):
    run = await ask(client, container, pages_url, plan("Shopping"), answer="It says milk, eggs.")
    assert run["status"] == "done" and not any(n.startswith("Nothing found") for n in run.get("notes", [])), run


async def test_a_step_that_really_fails_still_fails_the_run(client, container, pages_url):
    run = await ask(client, container, pages_url, plan("Shopping", fetch_id="broken"))
    assert run["status"] in ("failed", "partial"), run
    assert not any(n.startswith("Nothing found") for n in run.get("notes", []))


@pytest.mark.parametrize("value, empty", [
    (None, True), ("", True), ([], True), ({}, True), ('{"results": []}', True),
    ({"results": [], "type": "search", "notices": ["No results matched."]}, True),
    ({"results": [{"id": "p1"}]}, False), ({"text": "milk"}, False), ("milk", False), (0, False),
    ({"results": [], "page": {"id": "p1"}}, False), ({"results": [], "items": [1]}, False),
    ({"matches": [], "warnings": ["slow"]}, True), ({"tags": [], "notes": ["x"]}, False),
])
def test_what_counts_as_an_empty_result(value, empty):
    assert _is_empty(value) is empty

"""Adding MCP servers, against real local servers: names, duplicates, refreshes and servers that want sign-in."""
import socket
import threading
import time

import pytest

from atlas.infra.adapters.mcp import SIGN_IN
from tests.conftest import signup

MCPServer = pytest.importorskip("mcp.server.mcpserver").MCPServer
uvicorn = pytest.importorskip("uvicorn")


def _serve(app):  # type: ignore[no-untyped-def]
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return server, f"http://127.0.0.1:{port}/mcp"


@pytest.fixture(scope="module")
def notes_url():
    srv = MCPServer("notes")

    @srv.tool()
    def search_notes(query: str) -> str:
        """Search the user's personal notes by keyword."""
        return '{"matches": [{"id": "n1", "title": "rent"}]}'

    @srv.tool()
    def get_note(id: str) -> str:
        """Get one note by its id."""
        return "the note"
    server, url = _serve(srv.streamable_http_app())
    yield url
    server.should_exit = True


@pytest.fixture(scope="module")
def locked_url():
    async def app(scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] != "http":
            return
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"www-authenticate", b'Bearer resource_metadata="https://x.test/.well-known/oauth-protected-resource"')]})
        await send({"type": "http.response.body", "body": b""})
    server, url = _serve(app)
    yield url
    server.should_exit = True


async def add(client, me, app, url):  # type: ignore[no-untyped-def]
    return await client.post("/v1/tools/servers?wait=true", json={"app": app, "url": url}, headers=me["headers"])


async def test_a_refresh_of_an_unchanged_server_makes_no_model_calls_and_changes_nothing(client, notes_url):
    me = await signup(client, "r@x.io")
    await client.put("/v1/preferences", json={"enrich": "now"}, headers=me["headers"])   # descriptions while adding
    first = (await add(client, me, "notes", notes_url)).json()
    assert first["status"] == "ready" and first["report"]["enriched"] == 2, first
    again = await client.post(f"/v1/tools/servers/{first['id']}/refresh?wait=true", headers=me["headers"])
    assert again.status_code == 202
    servers = (await client.get("/v1/tools/servers", headers=me["headers"])).json()
    report = next(s for s in servers if s["id"] == first["id"])["report"]
    assert report["enriched"] == 0 and report["changed"] == 0 and report["added"] == first["report"]["added"]


async def test_the_same_server_cant_be_added_twice_under_another_name(client, notes_url):
    me = await signup(client, "d@x.io")
    assert (await add(client, me, "notes", notes_url)).json()["status"] == "ready"
    r = await add(client, me, "notes2", notes_url + "/")
    assert r.status_code == 409 and "already added, as 'notes'" in r.text


async def test_a_server_cant_take_the_name_of_a_built_in_app(client, notes_url):
    me = await signup(client, "n@x.io")
    r = await add(client, me, "gmail", notes_url)            # a built-in app in the test install
    assert r.status_code == 409 and "already has" in r.text
    tools = {t["name"] for t in (await client.get("/v1/tools", headers=me["headers"])).json()}
    assert "gmail__search_notes" not in tools


async def test_a_server_that_wants_sign_in_says_so_in_words(client, locked_url):
    me = await signup(client, "l@x.io")
    srv = (await add(client, me, "locked", locked_url)).json()
    assert srv["status"] == "needs_sign_in" and srv["error"] == SIGN_IN, srv

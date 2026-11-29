"""MCP results and failures, read the way the rest of Atlas reads any tool's (with a stand-in session, no network)."""
import contextlib
from types import SimpleNamespace as NS

import pytest

from atlas.domain.models import Binding, Principal, ToolCard
from atlas.infra.adapters import mcp
from atlas.infra.adapters.base import CallContext, UserVault
from atlas.infra.adapters.mcp import SIGN_IN, McpAdapter, McpServer
from atlas.services.reactive import classify

CARD = ToolCard(name="wiki__read", app="wiki", description="read a page", source="mcp",
                binding=Binding(kind="mcp", server_id="s1", original_name="read"))
CTX = CallContext(principal=Principal(user_id="u1"), vault=UserVault("u1", {}))


def text(t):
    return NS(type="text", text=t)


def result(*content, structured=None, error=False):
    return NS(content=list(content), structured_content=structured, is_error=error)


def serve(monkeypatch, *, call=None, pages=None, fail=None):
    """Swap the real session for one that answers as told."""
    asked = []

    class Session:
        async def call_tool(self, name, args):
            asked.append(("call", name, args))
            return call

        async def list_tools(self, params=None):
            cursor = getattr(params, "cursor", None)
            asked.append(("list", cursor))
            tools, nxt = pages[cursor]
            return NS(tools=[NS(name=n, description=f"does {n}", input_schema={"type": "object"}, output_schema=None,
                                annotations=None) for n in tools], next_cursor=nxt)

    @contextlib.asynccontextmanager
    async def session(url, headers=None, on_question=None):
        if fail is not None:
            raise fail
        yield Session()
    monkeypatch.setattr(mcp, "mcp_session", session)
    monkeypatch.setattr(mcp, "check_outbound_url", lambda *a, **k: None)
    return McpAdapter([McpServer(server_id="s1", owner="u1", url="https://wiki.test/mcp")]), asked


async def go(adapter):
    return await adapter.call(CARD, {"page": "x"}, CTX)


# ---------------------------------------------------------------- results
async def test_structured_results_are_used_as_they_come(monkeypatch):
    a, asked = serve(monkeypatch, call=result(text("ignored"), structured={"title": "Home"}))
    res = await go(a)
    assert res.ok and res.data == {"title": "Home"} and asked == [("call", "read", {"page": "x"})]   # its own name


async def test_json_sent_as_text_becomes_data_a_later_step_can_use(monkeypatch):
    a, _ = serve(monkeypatch, call=result(text('{"matches": [{"id": "n1"}]}')))
    assert (await go(a)).data == {"matches": [{"id": "n1"}]}


@pytest.mark.parametrize("body", ["Available pages: Overview, Setup", "{not json", "[1, 2"])
async def test_text_that_isnt_json_stays_text(monkeypatch, body):
    a, _ = serve(monkeypatch, call=result(text(body)))
    assert (await go(a)).data == body


# ---------------------------------------------------------------- a tool that reports a failure
@pytest.mark.parametrize("message, status, outcome", [
    ("Repository not found. Visit deepwiki.com to index it.", 404, "not_found"),
    ("Permission denied for this workspace", 403, "forbidden"),
    ("'repoName' is required", 400, "bad_args"),
    ("A page with that name already exists", 409, "conflict"),
    ("Something broke on our side", None, "error"),
])
async def test_a_tools_own_failure_is_read_from_its_words_and_never_counts_as_temporary(monkeypatch, message,
                                                                                        status, outcome):
    a, _ = serve(monkeypatch, call=result(text(message), error=True))
    res = await go(a)
    assert not res.ok and res.status == status and message in res.error
    assert classify(res.status, res.ok) == outcome != "transient"       # no automatic retry, no "may have happened"


async def test_a_tool_the_server_no_longer_has_says_to_refresh(monkeypatch):
    a, _ = serve(monkeypatch, call=result(text("Unknown tool: read"), error=True))
    res = await go(a)
    assert res.status == 404 and "refresh the server" in res.error


# ---------------------------------------------------------------- the server itself
async def test_a_server_that_wants_sign_in_says_so_in_words(monkeypatch):
    denied = Exception("401")
    denied.response = NS(status_code=401)                     # type: ignore[attr-defined]
    a, _ = serve(monkeypatch, fail=ExceptionGroup("unhandled errors in a TaskGroup", [denied]))
    res = await go(a)
    assert res.status == 401 and res.error == SIGN_IN and classify(res.status, res.ok) == "auth"


async def test_a_server_that_cant_be_reached_is_the_one_temporary_failure(monkeypatch):
    a, _ = serve(monkeypatch, fail=ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("refused")]))
    res = await go(a)
    assert res.status == 503 and classify(res.status, res.ok) == "transient"
    assert "ConnectionError: refused" in res.error and "TaskGroup" not in res.error


# ---------------------------------------------------------------- the tool list
async def test_every_page_of_a_long_tool_list_is_fetched(monkeypatch):
    a, asked = serve(monkeypatch, pages={None: (["a", "b"], "p2"), "p2": (["c"], "p3"), "p3": (["d"], None)})
    assert [t["name"] for t in await a.list_tools("s1")] == ["a", "b", "c", "d"]
    assert [x for x in asked if x[0] == "list"] == [("list", None), ("list", "p2"), ("list", "p3")]


async def test_a_server_that_never_stops_paging_is_cut_off(monkeypatch):
    class Endless(dict):
        def __missing__(self, cursor):
            return (["t"], "again")
    a, asked = serve(monkeypatch, pages=Endless())
    assert len(await a.list_tools("s1")) == mcp.MAX_LIST_PAGES

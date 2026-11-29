"""The run as a graph (GET /v1/runs/{id}/flow), and the two pending fixes it shipped with: a tool's contract names where
it sends, and MCP calls are held to the same address and size rules as HTTP tools."""
import contextlib
from typing import Any

import httpx
import pytest

from atlas.domain.models import Binding, Principal, Risk, ToolCard
from atlas.domain.policy import PolicyEngine, destination
from atlas.infra.adapters import mcp
from atlas.infra.adapters.base import CallContext, UserVault
from atlas.infra.adapters.http import MAX_RESPONSE_BYTES
from atlas.infra.adapters.mcp import McpAdapter, McpServer
from atlas.infra.llm.base import ScriptedLLM
from tests.conftest import signup

LOOKUP = {"app": "crm", "name": "get_customer", "description": "Read a customer's record by name.", "method": "GET",
          "endpoint": "https://crm.example.com/customers", "capabilities": ["look up customer"],
          "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
          "output_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}
NOTE = {"app": "crm", "name": "add_note", "description": "Add a note to a customer record.", "method": "POST",
        "endpoint": "https://crm.example.com/notes", "capabilities": ["add note"],
        "input_schema": {"type": "object", "properties": {"customer": {"type": "string"}, "text": {"type": "string"}},
                         "required": ["customer", "text"]}}
PLAN = {"needs": [{"outcome": "note added", "tool": "add note"}], "goal": "Note on Ada", "nodes": [
    {"id": "look", "type": "tool", "capability": "look up customer", "args": {"name": "Ada"}},
    {"id": "note", "type": "tool", "capability": "add note", "deps": ["look"],
     "args": {"customer": "${look.id}", "text": "called"}}]}


async def test_the_flow_has_each_step_what_passed_and_what_each_was_given(client, container):
    me = await signup(client, "f@x.io")
    for tool in (LOOKUP, NOTE):
        assert (await client.post("/v1/tools", json=tool, headers=me["headers"])).status_code == 201
    container.http_client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"id": "c42"} if r.url.path == "/customers" else {"ok": True})))
    container.models.llm_override = lambda uid: ScriptedLLM({"plan": PLAN, "answer": {"reply": "Added."}})
    run = (await client.post("/v1/chat?wait=true", json={"session_id": "s1", "message": "note that I called Ada"},
                             headers=me["headers"])).json()
    flow = (await client.get(f"/v1/runs/{run['run_id']}/flow", headers=me["headers"])).json()
    by = {n["id"]: n for n in flow["nodes"]}
    assert [(n["id"], n["column"]) for n in flow["nodes"]] == [("look", 0), ("note", 1)]
    assert {"from": "look", "to": "note", "label": "id"} in flow["edges"]
    assert '"Ada"' in by["look"]["calls"][0]["args"] and "c42" in by["look"]["calls"][0]["result"]
    assert by["look"]["state"] == "done" and by["look"]["calls"][0]["ok"] is True
    other = await signup(client, "o@x.io")
    assert (await client.get(f"/v1/runs/{run['run_id']}/flow", headers=other["headers"])).status_code == 404


# ---------------------------------------------------------------- #2 where a call goes
def test_a_contract_names_where_its_calls_go():
    pe = PolicyEngine()
    pe.grant("u1", "hook__post", "session", "s1", {"webhook_target": "https://a.test", "text": "hi"}, ["webhook_target"])
    assert pe.granted("u1", "hook__post", "s1", {"webhook_target": "https://a.test", "text": "bye"}, ["webhook_target"])
    assert not pe.granted("u1", "hook__post", "s1", {"webhook_target": "https://evil.test", "text": "hi"}, ["webhook_target"])


def test_without_a_known_destination_allowing_a_call_allows_only_that_exact_call():
    pe = PolicyEngine()
    pe.grant("u1", "x__do", "session", "s1", {"body": "x"})
    assert pe.granted("u1", "x__do", "s1", {"body": "x"})
    assert not pe.granted("u1", "x__do", "s1", {"body": "y"}) and not pe.granted("u1", "x__do", "s1", {"to": "anyone"})
    assert destination({"body": "x"}).startswith("x")


async def test_the_contract_field_reaches_the_registry(client, container):
    me = await signup(client, "d@x.io")
    hook = {**NOTE, "name": "post", "destination_args": ["customer"]}
    assert (await client.post("/v1/tools", json=hook, headers=me["headers"])).status_code == 201
    tool = next(t for t in (await client.get("/v1/tools", headers=me["headers"])).json() if t["name"] == "crm__post")
    entry = (await client.get(f"/v1/tools/{tool['id']}", headers=me["headers"])).json()
    assert entry["contract"]["destination_args"] == ["customer"]


# ---------------------------------------------------------------- #4 MCP held to the same rules
CARD = ToolCard(name="srv__read", app="srv", description="d", risk=Risk.READ, source="mcp", owner="u1",
                binding=Binding(kind="mcp", server_id="s1", original_name="read"))
CTX = CallContext(principal=Principal(user_id="u1"), vault=UserVault("u1", {}))


async def test_an_mcp_server_at_a_private_address_is_refused_at_call_time():
    adapter = McpAdapter([McpServer(server_id="s1", owner="u1", url="https://10.0.0.5/mcp")], allow_private=False)
    res = await adapter.call(CARD, {}, CTX)
    assert not res.ok and res.status == 403 and "blocked address" in res.error


async def test_an_mcp_answer_too_big_is_refused(monkeypatch):
    class Result:
        structuredContent = {"text": "x" * (MAX_RESPONSE_BYTES + 10)}
        content: list[Any] = []
        isError = False

    class Session:
        async def call_tool(self, name: str, args: dict[str, Any]) -> Result:
            return Result()

    @contextlib.asynccontextmanager
    async def session(url: str, headers: Any = None, on_question: Any = None):  # type: ignore[no-untyped-def]
        yield Session()

    monkeypatch.setattr(mcp, "mcp_session", session)
    res = await McpAdapter([McpServer(server_id="s1", owner="u1", url="https://srv.test/mcp")]).call(CARD, {}, CTX)
    assert not res.ok and "bigger than" in res.error


@pytest.mark.parametrize("url", ["https://srv.test/mcp"])
async def test_a_normal_mcp_answer_still_comes_through(monkeypatch, url):
    class Result:
        structuredContent = {"ok": 1}
        content: list[Any] = []
        isError = False

    class Session:
        async def call_tool(self, name: str, args: dict[str, Any]) -> Result:
            return Result()

    @contextlib.asynccontextmanager
    async def session(u: str, headers: Any = None, on_question: Any = None):  # type: ignore[no-untyped-def]
        yield Session()

    monkeypatch.setattr(mcp, "mcp_session", session)
    res = await McpAdapter([McpServer(server_id="s1", owner="u1", url=url)]).call(CARD, {}, CTX)
    assert res.ok and res.data == {"ok": 1}

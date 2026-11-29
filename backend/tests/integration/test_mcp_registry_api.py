"""Browsing the MCP Registry and adding a server from it (a stand-in registry; the remote server is real)."""
import json
from urllib.parse import unquote

import httpx
import pytest

from tests.conftest import signup
from tests.integration.test_mcp_onboarding import _serve

MCPServer = pytest.importorskip("mcp.server.mcpserver").MCPServer
pytest.importorskip("uvicorn")


@pytest.fixture
def entries():
    srv = MCPServer("weather")

    @srv.tool()
    def get_forecast(city: str) -> str:
        """Get tomorrow's weather forecast for a city."""
        return "sunny"
    _, url = _serve(srv.streamable_http_app())
    return {
        "com.example/weather-mcp": {"name": "com.example/weather-mcp", "version": "1.0.0", "description": "Forecasts",
                                    "remotes": [{"type": "streamable-http", "url": url}]},
        "io.github.modelcontextprotocol/server-filesystem": {
            "name": "io.github.modelcontextprotocol/server-filesystem", "version": "2.4.1",
            "packages": [{"registryType": "npm", "identifier": "@modelcontextprotocol/server-filesystem",
                          "version": "2.4.1", "transport": {"type": "stdio"},
                          "packageArguments": [{"type": "positional", "valueHint": "allowed_directory", "isRequired": True}],
                          "environmentVariables": [{"name": "FS_TOKEN", "isRequired": True, "isSecret": True}]}]},
    }


@pytest.fixture
def registry(container, entries):  # type: ignore[no-untyped-def]
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        path = unquote(request.url.path)
        if path == "/v0/servers":
            q = request.url.params["search"]
            hits = [{"server": e, "_meta": {}} for name, e in entries.items() if q in name]
            return httpx.Response(200, json={"servers": hits, "metadata": {"count": len(hits)}})
        name = path.removeprefix("/v0/servers/").removesuffix("/versions/latest")
        return httpx.Response(200, json={"server": entries[name]}) if name in entries else httpx.Response(404)
    container.registry.http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return asked


async def test_searching_shows_each_server_and_the_ways_to_use_it(client, registry):
    me = await signup(client, "b@x.io")
    found = (await client.get("/v1/tools/registry?q=filesystem", headers=me["headers"])).json()
    assert [f["name"] for f in found] == ["io.github.modelcontextprotocol/server-filesystem"]
    way = found[0]["options"][0]
    assert way["command"][:3] == ["npx", "-y", "@modelcontextprotocol/server-filesystem@2.4.1"]
    assert way["inputs"][0]["hint"] == "allowed_directory" and way["env"][0]["secret"] is True
    assert found[0]["suggested_app"] == "filesystem"
    assert registry[0].params["version"] == "latest"


async def test_adding_a_remote_server_from_the_registry(client, registry):
    me = await signup(client, "w@x.io")
    r = await client.post("/v1/tools/registry/add?wait=true", headers=me["headers"],
                          json={"name": "com.example/weather-mcp", "option": "remote:0", "app": "weather"})
    assert r.status_code == 202 and r.json()["status"] == "ready", r.text
    tools = {t["name"] for t in (await client.get("/v1/tools", headers=me["headers"])).json()}
    assert "weather__get_forecast" in tools


async def test_a_program_comes_back_as_its_exact_command_to_approve_first(client, registry):
    me = await signup(client, "f@x.io")
    body = {"name": "io.github.modelcontextprotocol/server-filesystem", "option": "package:0", "app": "files"}
    missing = await client.post("/v1/tools/registry/add", headers=me["headers"], json=body)
    assert missing.status_code == 400 and "allowed_directory" in missing.text and "FS_TOKEN" in missing.text

    filled = {**body, "inputs": {"arg:0": "C:/Users/me/Documents"}, "env": {"FS_TOKEN": "t-secret"}}
    preview = (await client.post("/v1/tools/registry/add", headers=me["headers"], json=filled)).json()
    assert preview == {"needs_approval": True, "app": "files", "env": ["FS_TOKEN"],
                       "command": ["npx", "-y", "@modelcontextprotocol/server-filesystem@2.4.1", "C:/Users/me/Documents"]}
    assert "t-secret" not in json.dumps(preview)
    assert (await client.get("/v1/tools/servers", headers=me["headers"])).json() == []   # nothing added, nothing ran


async def test_the_caller_cant_slip_in_its_own_command(client, registry):
    me = await signup(client, "c@x.io")
    r = await client.post("/v1/tools/registry/add", headers=me["headers"], json={
        "name": "io.github.modelcontextprotocol/server-filesystem", "option": "package:0", "app": "files",
        "inputs": {"arg:0": "C:/x & calc.exe"}, "approved": True})
    assert r.status_code == 400                                 # a fill-in is a value, never more command


async def test_someone_who_isnt_the_owner_sees_programs_as_unavailable(client, registry):
    await signup(client, "owner@x.io")
    guest = await signup(client, "guest@x.io")
    found = (await client.get("/v1/tools/registry?q=filesystem", headers=guest["headers"])).json()
    assert "owner" in found[0]["options"][0]["why_not"]

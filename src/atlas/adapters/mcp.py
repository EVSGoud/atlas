"""The only place in the system that speaks MCP.

Listing (ingestion) and calling go through the official MCP client SDK over
Streamable HTTP. Sessions are per (user, server) because each user's auth differs.
Works with the MCP Python SDK 2.x (`streamable_http_client`) and 1.x (`streamablehttp_client`).
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Any, AsyncIterator

from atlas.adapters.base import CallContext
from atlas.models import ToolCard, ToolResult


@dataclass
class McpServer:
    server_id: str
    owner: str
    url: str
    auth_ref: str | None = None


@contextlib.asynccontextmanager
async def mcp_session(url: str, headers: dict[str, str] | None = None) -> AsyncIterator[Any]:
    from mcp import ClientSession
    headers = headers or {}
    try:  # SDK 2.x
        import httpx2
        from mcp.client.streamable_http import streamable_http_client
        async with httpx2.AsyncClient(headers=headers, timeout=30) as http:
            async with streamable_http_client(url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
    except ImportError:  # SDK 1.x
        from mcp.client.streamable_http import streamablehttp_client
        async with streamablehttp_client(url, headers=headers) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


class McpAdapter:
    def __init__(self) -> None:
        self.servers: dict[str, McpServer] = {}

    def register_server(self, server: McpServer) -> None:
        self.servers[server.server_id] = server

    async def list_tools(self, server_id: str, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        srv = self.servers[server_id]
        async with mcp_session(srv.url, headers) as session:
            res = await session.list_tools()
            return [{"name": t.name, "description": t.description or "",
                     "inputSchema": getattr(t, "inputSchema", None) or getattr(t, "input_schema", {})}
                    for t in res.tools]

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult:
        b = card.binding
        srv = self.servers.get(b.server_id or "")
        if srv is None:
            return ToolResult(ok=False, error=f"unknown MCP server {b.server_id}", status=500)
        if srv.owner not in ("system", ctx.principal.user_id):
            return ToolResult(ok=False, error="server not owned by caller", status=403)
        headers = ctx.vault.auth_headers(ctx.principal.user_id, b.auth_ref) if b.auth_ref else {}
        # Production: keep a pool of open sessions keyed by (user_id, server_id).
        try:
            async with mcp_session(srv.url, headers) as session:
                res = await session.call_tool(b.original_name or card.name, args)
        except Exception as e:  # transport-level failure
            return ToolResult(ok=False, error=f"mcp transport: {e}", status=503)
        structured = getattr(res, "structuredContent", None) or getattr(res, "structured_content", None)
        blocks = []
        for c in getattr(res, "content", []) or []:
            blocks.append(c.text if getattr(c, "type", "") == "text" else {"type": getattr(c, "type", "?")})
        data = structured if structured else (blocks[0] if len(blocks) == 1 else blocks)
        is_error = getattr(res, "isError", None) or getattr(res, "is_error", False)
        if is_error:
            return ToolResult(ok=False, error=str(data)[:500], status=500)
        return ToolResult(ok=True, data=data, status=200)

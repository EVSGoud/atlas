"""The only place in the system that speaks MCP.

Listing (ingestion) and calling go through the official MCP client SDK over
Streamable HTTP. Sessions are per (user, server) because each user's auth differs.
Works with the MCP Python SDK 2.x (`streamable_http_client`) and 1.x (`streamablehttp_client`).

What a tool's failure means is worked out here, so the rest of Atlas reads MCP failures like any other: a server
that wants sign-in is 401, a tool that says it couldn't find something is 404, one that rejects its arguments is 400,
and a server that can't be reached is 503 (the only one that counts as temporary).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from atlas.core.errors import BadRequest
from atlas.core.security import check_outbound_url
from atlas.domain.models import ToolCard, ToolResult
from atlas.infra.adapters.base import CallContext
from atlas.infra.adapters.http import MAX_RESPONSE_BYTES
from atlas.infra.adapters.mcp_local import LocalServerFailed, LocalServers

MAX_LIST_PAGES = 50               # a server that keeps handing back a cursor is stopped here, not followed forever
SIGN_IN = "this server needs sign-in: press Sign in next to it in Tools"

# what a tool's own error message says, read as a status (first match wins); anything else is a plain failure
_SAYS = [
    (re.compile(r"\b(unknown tool|tool not found|no such tool|tool .{0,40} (does not exist|not found))\b", re.I), 404),
    (re.compile(r"\b(not found|does not exist|doesn't exist|no such|cannot find|could not find|couldn't find|"
                r"unknown (id|file|path|item|repo|repository|user|page))\b", re.I), 404),
    (re.compile(r"\b(unauthori[sz]ed|sign[ -]?in|log ?in required|invalid token|expired token)\b", re.I), 401),
    (re.compile(r"\b(forbidden|permission denied|not permitted|not allowed|access denied)\b", re.I), 403),
    (re.compile(r"\b(invalid|is required|must be|missing (required )?(argument|parameter|field)|validation error|"
                r"bad request|malformed)\b", re.I), 400),
    (re.compile(r"\b(already exists|conflict)\b", re.I), 409),
    (re.compile(r"\b(rate limit|too many requests)\b", re.I), 429),
]


@dataclass
class McpServer:
    server_id: str
    owner: str
    url: str
    auth_ref: str | None = None
    command: list[str] | None = None          # a program on this computer (stdio) instead of an address
    env: dict[str, str] = field(default_factory=dict)


class ServerRefused(Exception):
    """The server answered with an HTTP error. The SDK reports these as a bare JSON-RPC error (-32603) and drops the
    status, so it's noted on the way in (a response hook) and raised with the status kept."""

    def __init__(self, status: int, challenge: str = "") -> None:
        super().__init__(f"the server answered {status}")
        self.response = type("Response", (), {"status_code": status})()
        self.challenge = challenge             # WWW-Authenticate: where to sign in, for when sign-in is built


ASK_READ_TIMEOUT_S = 300   # a call's reply stream may sit quiet while the person answers the server's question


def asking(ask: Any, server: str) -> Any:
    """The SDK's elicitation callback for one call: the server's question goes to `ask` (the run's, see
    Executor._asker), read and checked first (domain/elicitation.py). No `ask` (a backup, an undo, a listing): declined."""
    from mcp import types

    from atlas.domain.elicitation import read_request

    async def on_question(context: Any, params: Any) -> Any:
        if ask is None:
            return types.ElicitResult(action="decline")
        got = await ask(read_request(params, server))
        return types.ElicitResult(action=got.get("action", "cancel"), content=got.get("content"))
    return on_question


@contextlib.asynccontextmanager
async def mcp_session(url: str, headers: dict[str, str] | None = None, on_question: Any = None) -> AsyncIterator[Any]:
    """An open session with a remote MCP server (Streamable HTTP), with these headers. A refused request is raised with
    its HTTP status kept; `on_question` takes the server's questions to the person."""
    from mcp import ClientSession
    headers = headers or {}
    asks = {"elicitation_callback": on_question} if on_question else {}
    try:  # SDK 2.x
        import httpx2
        from mcp.client.streamable_http import streamable_http_client
    except ImportError:
        httpx2 = None                                                       # type: ignore[assignment]
    if httpx2 is not None:
        refused: list[tuple[int, str]] = []

        async def note(response: Any) -> None:
            # only a refused request counts: a 405 for the optional event stream, or a 404 when the session is
            # closed, are normal and the session carries on
            if response.status_code >= 400 and response.request.method == "POST":
                refused.append((response.status_code, response.headers.get("www-authenticate", "")))
        timeout = httpx2.Timeout(30, read=ASK_READ_TIMEOUT_S) if on_question else 30
        try:
            async with httpx2.AsyncClient(headers=headers, timeout=timeout, event_hooks={"response": [note]}) as http:
                async with streamable_http_client(url, http_client=http) as (read, write):
                    async with ClientSession(read, write, **asks) as session:
                        await session.initialize()
                        yield session
        except Exception as e:
            if refused:
                raise ServerRefused(*refused[0]) from e
            raise
    else:
        # SDK 1.x
        from mcp.client.streamable_http import streamablehttp_client  # type: ignore[attr-defined]
        async with streamablehttp_client(url, headers=headers) as (read, write, _):
            async with ClientSession(read, write, **asks) as session:
                await session.initialize()
                yield session


def _hints(tool: Any) -> dict[str, Any]:
    dump = getattr(getattr(tool, "annotations", None), "model_dump", None)
    return dump(by_alias=True, exclude_none=True) if dump else {}


def _field(obj: Any, *names: str) -> Any:
    """SDK 2.x names fields in snake_case, 1.x in camelCase."""
    for n in names:
        value = getattr(obj, n, None)
        if value is not None:
            return value
    return None


def status_of(error: BaseException) -> int | None:
    """The HTTP status somewhere inside a transport failure: the SDK wraps it in task-group errors."""
    seen: list[BaseException] = [error]
    while seen:
        e = seen.pop()
        code = getattr(getattr(e, "response", None), "status_code", None)
        if isinstance(code, int):
            return code
        seen += list(getattr(e, "exceptions", None) or [])
        seen += [x for x in (e.__cause__, e.__context__) if x is not None]
    return None


def challenge_of(error: BaseException) -> str:
    """The WWW-Authenticate header the server refused with, if any (see ServerRefused)."""
    seen: list[BaseException] = [error]
    while seen:
        e = seen.pop()
        if isinstance(e, ServerRefused):
            return e.challenge
        seen += list(getattr(e, "exceptions", None) or [])
        seen += [x for x in (e.__cause__, e.__context__) if x is not None]
    return ""


def wanted_scope(challenge: str) -> str | None:
    """`Bearer error="insufficient_scope", scope="files:write"`: signed in, but this needs more access. None when the
    refusal is something else."""
    if "insufficient_scope" not in challenge:
        return None
    m = re.search(r'scope="([^"]*)"', challenge)
    return m.group(1) if m else ""


def explain(error: BaseException) -> str:
    """A transport failure in words a person (and the rethink) can act on, instead of 'unhandled errors in a
    TaskGroup'."""
    if isinstance(error, LocalServerFailed):
        return str(error)
    code = status_of(error)
    if code == 401:
        return SIGN_IN
    if code == 403:
        return "the server refused the request (403): the sign-in or key doesn't allow it"
    if code == 404:
        return "nothing answers at this address (404): check the server's URL"
    if code is not None:
        return f"the server answered {code}"
    leaf = error
    while getattr(leaf, "exceptions", None):
        leaf = leaf.exceptions[0]                                              # type: ignore[attr-defined]
    return f"couldn't reach the server: {type(leaf).__name__}: {leaf}"[:300]


def read_status(message: str) -> int | None:
    """The HTTP status an error message implies ("401 Unauthorized" → 401), or None."""
    for rx, code in _SAYS:
        if rx.search(message):
            return code
    return None


def _as_data(text: str) -> Any:
    """A result sent as JSON text (a common habit of servers without an output schema) becomes the data itself, so a
    later step can use its fields. Anything else stays text."""
    t = text.strip()
    if t[:1] in ("{", "[") and t[-1:] in ("}", "]"):
        try:
            return json.loads(t)
        except ValueError:
            return text
    return text


class McpAdapter:
    """Built per request with only the caller's servers, so a user's tools can never be
    routed to another user's server."""

    def __init__(self, servers: list[McpServer] | None = None, *, allow_private: bool = True,
                 local: LocalServers | None = None) -> None:
        self.servers: dict[str, McpServer] = {s.server_id: s for s in servers or []}
        self.allow_private = allow_private
        self.local = local

    def register_server(self, server: McpServer) -> None:
        """Let this adapter call the server's tools."""
        self.servers[server.server_id] = server

    def _open(self, srv: McpServer, headers: dict[str, str] | None,
              ask: Any = None, server: str = "") -> contextlib.AbstractAsyncContextManager[Any]:
        if srv.command:
            if self.local is None:
                raise LocalServerFailed("programs on this computer can only run in the desktop app")
            return self.local.session(srv.server_id, srv.command, srv.env, ask=asking(ask, server) if ask else None)
        return mcp_session(srv.url, headers, on_question=asking(ask, server) if ask else None)

    async def list_tools(self, server_id: str, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """Every tool the server has: a long list comes in pages, and each page is fetched."""
        from mcp import types
        srv = self.servers[server_id]
        out: list[dict[str, Any]] = []
        async with self._open(srv, headers) as session:
            cursor = None
            for _ in range(MAX_LIST_PAGES):
                res = await session.list_tools(**({"params": types.PaginatedRequestParams(cursor=cursor)} if cursor else {}))
                out += [{"name": t.name, "description": t.description or "",
                         "inputSchema": _field(t, "input_schema", "inputSchema") or {},
                         "outputSchema": _field(t, "output_schema", "outputSchema"),
                         "annotations": _hints(t)}
                        for t in res.tools]
                cursor = _field(res, "next_cursor", "nextCursor")
                if not cursor:
                    break
        return out

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult:
        """Call a tool on its MCP server, as the person: signed in where the server needs it, the address checked, the
        answer capped in size, and the server's questions passed to the person."""
        b = card.binding
        srv = self.servers.get(b.server_id or "")
        if srv is None:
            return ToolResult(ok=False, error=f"unknown MCP server {b.server_id}", status=500)
        if srv.owner not in ("system", ctx.principal.user_id):
            return ToolResult(ok=False, error="server not owned by caller", status=403)
        if not srv.command:
            try:                           # the address now, not as it was when the server was added
                await asyncio.to_thread(check_outbound_url, srv.url, allow_private=self.allow_private)
            except BadRequest as e:
                return ToolResult(ok=False, error=f"blocked address: {e}", status=403)
        headers = ctx.vault.auth_headers(ctx.principal.user_id, b.auth_ref) if b.auth_ref else {}
        try:                           # a remote server: a connection per call; a local one stays running
            async with self._open(srv, headers, ask=ctx.extra.get("ask"), server=card.app) as session:
                res = await session.call_tool(b.original_name or card.name, args)
        except Exception as e:  # transport-level failure: the server said no, or couldn't be reached
            code = status_of(e)
            more = wanted_scope(challenge_of(e)) if code == 403 else None
            if more is not None and b.auth_ref:
                # signed in, but not allowed this yet: a sign-in that asks for the extra access fixes it (as 401,
                # the run pauses for that sign-in instead of failing the step)
                ctx.vault.want_more(b.auth_ref, more)
                return ToolResult(ok=False, status=401,
                                  error=f"this needs more access{f' ({more})' if more else ''}: sign in again to allow it")
            return ToolResult(ok=False, error=explain(e), status=code if code in (401, 403, 404, 429) else 503)
        structured = _field(res, "structured_content", "structuredContent")
        blocks: list[Any] = []
        for c in getattr(res, "content", []) or []:
            blocks.append(c.text if getattr(c, "type", "") == "text" else {"type": getattr(c, "type", "?")})
        if structured:
            data = structured
        elif len(blocks) == 1:
            data = _as_data(blocks[0]) if isinstance(blocks[0], str) else blocks[0]
        else:
            data = blocks
        if len(json.dumps(data, default=str)) > MAX_RESPONSE_BYTES:
            return ToolResult(ok=False, error=f"the answer is bigger than {MAX_RESPONSE_BYTES // 1_000_000} MB", status=502)
        if _field(res, "is_error", "isError"):
            # the tool ran and reported a failure: it is not the server being down, so it isn't retried. Its own
            # words go to the rethink, with a status read from them when they say what went wrong.
            message = (data if isinstance(data, str) else json.dumps(data, default=str))[:500]
            code = read_status(message)
            if code == 404 and _SAYS[0][0].search(message):
                message += " (the server no longer lists this tool: refresh the server)"
            return ToolResult(ok=False, error=message, status=code)     # None: a plain failure, never "temporary"
        return ToolResult(ok=True, data=data, status=200)

"""A small MCP server that runs as a program over stdio, for the local-server tests (not collected by pytest)."""
import asyncio
import json
import os
import sys

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel

srv = MCPServer("counter")
count = {"n": 0}


@srv.tool()
def bump() -> dict[str, int]:
    """Add one to a counter this program keeps in memory."""
    count["n"] += 1
    return {"count": count["n"]}


@srv.tool()
def environment() -> str:
    """Report the environment variables this program was given."""
    return json.dumps(sorted(os.environ))        # text: its declared result is {"result": "<that text>"}


@srv.tool()
def word() -> str:
    """Say the word set for this program."""
    return os.environ.get("WORD", "")


class Name(BaseModel):
    name: str


@srv.tool()
async def greet(ctx: Context) -> str:
    """Greet the person by name, asking for it."""
    got = await ctx.elicit("What's your name?", Name)
    return f"hello {got.data.name}" if got.action == "accept" else f"no name: {got.action}"


@srv.tool()
async def greet_slowly(ctx: Context) -> str:
    """Wait a moment, then ask for a name."""
    await asyncio.sleep(2)           # long enough that two calls overlap even on a busy machine
    got = await ctx.elicit("What's your name?", Name)
    return f"hello {got.data.name}" if got.action == "accept" else f"no name: {got.action}"


@srv.tool()
def crash() -> str:
    """Stop this program at once."""
    print("about to stop: something went wrong", file=sys.stderr, flush=True)
    os._exit(3)


if __name__ == "__main__":
    srv.run("stdio")

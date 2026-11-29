"""Tool catalog for the caller: list, search, enable/disable, register one endpoint, add MCP servers and OpenAPI specs."""
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, RateLimiter, container, limiter, scoped
from atlas.container import Container
from atlas.core.errors import Forbidden
from atlas.domain.models import Principal, ToolContract
from atlas.services.onboarding import contract_from_card
from atlas.services.search.router import ToolRouter

router = APIRouter(prefix="/tools", tags=["tools"])


class McpBody(BaseModel):
    app: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    url: str | None = Field(default=None, max_length=500)
    auth_ref: str | None = Field(default=None, max_length=100)
    # or a program on this computer (desktop app only): what to run, its environment, and the person's yes to it
    command: list[str] | None = Field(default=None, min_length=1, max_length=40)
    env: dict[str, str] | None = Field(default=None, max_length=40)
    approved: bool = False


class OpenApiBody(BaseModel):
    app: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    spec: dict[str, Any]
    base_url: str = Field(max_length=500)
    auth_ref: str | None = None


class ToolBody(ToolContract):
    shared: bool = False                        # admins: everyone gets this tool, each with their own credentials


class EnableBody(BaseModel):
    enabled: bool


def _public(card: Any) -> dict[str, Any]:
    return {"id": card.id, "name": card.name, "app": card.app, "description": card.enriched_description or card.description,
            "risk": card.risk.value, "owner": "you" if card.owner != "system" else "system", "source": card.source,
            "capabilities": card.capabilities, "version": card.version, "checked": bool(card.binding.expected_output),
            "undoable": bool(card.binding.saga.compensate_tool)}


@router.get("")
async def list_tools(everything: bool = False, p: Principal = Depends(scoped("tools:read")), s: AsyncSession = DB,
                     c: Container = Depends(container)) -> list[dict[str, Any]]:
    """What you can use; with ?everything=true, the whole registry as you see it, each marked `offered` or not."""
    policy = await c.policies.engine_for(s, p.user_id)
    tools = [{**_public(t), "offered": policy.can_offer(p, t)} for t in (await c.catalog.toolset(s, p.user_id)).all()]
    return tools if everything else [t for t in tools if t["offered"]]


def _contract(body: ToolBody, p: Principal) -> ToolContract:
    if body.shared and "admin" not in p.scopes:
        raise Forbidden("only admins can add a tool for everyone")
    return ToolContract(**body.model_dump(exclude={"shared"}))


@router.post("/check")
async def check_tool(body: ToolBody, p: Principal = Depends(scoped("tools:read")), s: AsyncSession = DB,
                     c: Container = Depends(container)) -> dict[str, Any]:
    """A preview: the rules, the risk and the request this tool would make. Nothing is saved."""
    return await c.onboarding.review_tool(s, p.user_id, _contract(body, p), admin="admin" in p.scopes, shared=body.shared)


@router.post("", status_code=201)
async def register_tool(body: ToolBody, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = DB,
                        c: Container = Depends(container)) -> dict[str, Any]:
    """Add one endpoint to the registry, or update it. See docs/TOOL_CONTRACT.md."""
    contract = _contract(body, p)
    models = await c.models.for_user(s, p.user_id)
    return await c.onboarding.register_tool(s, p.user_id, contract, admin="admin" in p.scopes, shared=body.shared,
                                            llm=models.llm, embedder=models.embedder)


@router.get("/search")
async def search_tools(q: str = Query(min_length=1, max_length=500), k: int = Query(8, ge=1, le=30),
                       p: Principal = Depends(scoped("tools:read")), s: AsyncSession = DB,
                       c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/tools/search: the tools that best fit a request, as the planner would find them."""
    models = await c.models.for_user(s, p.user_id)
    router_ = ToolRouter(session=s, index=c.index, tools=await c.catalog.toolset(s, p.user_id), embedder=models.embedder,
                         policy=await c.policies.engine_for(s, p.user_id), principal=p,
                         version=await c.catalog.version(s))
    return [_public(t) for t in await router_.search(q, k=k)]


@router.patch("/{tool_id}")
async def set_enabled(tool_id: str, body: EnableBody, p: Principal = Depends(scoped("tools:write")),
                      s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, Any]:
    """PATCH /v1/tools/{id}: turn a tool on or off for this person."""
    await c.catalog.set_enabled(s, p.user_id, tool_id, body.enabled)
    return {"id": tool_id, "enabled": body.enabled}


@router.delete("/{tool_id}", status_code=204)
async def remove_tool(tool_id: str, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = DB,
                      c: Container = Depends(container)) -> None:
    """DELETE /v1/tools/{id}: remove a tool this person added (admins: a shared one)."""
    await c.onboarding.remove_tool(s, p.user_id, tool_id, admin="admin" in p.scopes)


@router.get("/servers")
async def list_servers(p: Principal = Depends(scoped("tools:read")), s: AsyncSession = DB,
                       c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/tools/servers: this person's MCP servers and their status."""
    return await c.servers.of(s, p.user_id)


@router.post("/servers", status_code=202)
async def add_server(body: McpBody, wait: bool = False, p: Principal = Depends(scoped("tools:write")),
                     c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """POST /v1/tools/servers: add an MCP server by address, or a program on this computer (approved first)."""
    await rl.check(p.user_id, "tools")
    return await c.servers.add(p, app=body.app, url=body.url, command=body.command, env=body.env,
                               auth_ref=body.auth_ref, approved=body.approved, wait=wait)


# ------------------------------------------------------------------ the official MCP Registry
class RegistryAddBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)            # the registry's name for it, e.g. io.github.x/notes
    option: str = Field(pattern=r"^(remote|package):\d{1,2}$")  # which way to use it, from the search result
    app: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    inputs: dict[str, str] = Field(default_factory=dict, max_length=40)   # what the entry leaves to the person
    env: dict[str, str] = Field(default_factory=dict, max_length=40)
    approved: bool = False


@router.get("/registry")
async def search_registry(q: str = Query(min_length=1, max_length=100), p: Principal = Depends(scoped("tools:read")),
                          c: Container = Depends(container)) -> list[dict[str, Any]]:
    """Servers in the official MCP Registry, with the ways each can be used here."""
    return await c.servers.search_registry(p, q)


@router.post("/registry/add", status_code=202)
async def add_from_registry(body: RegistryAddBody, wait: bool = False, p: Principal = Depends(scoped("tools:write")),
                            c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """Add a server from the registry. A program to run comes back first as the exact command, for the person to
    approve; sending it again with approved: true adds it. The command is built from the registry's entry, not
    taken from the caller."""
    await rl.check(p.user_id, "tools")
    return await c.servers.add_from_registry(p, name=body.name, option=body.option, app=body.app, inputs=body.inputs,
                                             env=body.env, approved=body.approved, wait=wait)


@router.post("/servers/{server_id}/refresh", status_code=202)
async def refresh_server(server_id: str, wait: bool = False, p: Principal = Depends(scoped("tools:write")),
                         c: Container = Depends(container)) -> dict[str, str]:
    """POST /v1/tools/servers/{id}/refresh: read a server's tools again."""
    return await c.servers.refresh(p, server_id, wait=wait)


@router.post("/servers/{server_id}/sign-in")
async def sign_in_server(server_id: str, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = DB,
                         c: Container = Depends(container)) -> dict[str, Any]:
    """For a server that asks for sign-in: the address of its sign-in page, and which site that is, to show the person
    before sending them there. The address is the sign-in itself (single use, ten minutes, tied to this person), not a
    reusable connect link."""
    return await c.servers.sign_in(s, p, server_id)


class SignInAppBody(BaseModel):
    client_id: str = Field(min_length=1, max_length=300)
    client_secret: str = Field(default="", max_length=2000)


@router.put("/servers/{server_id}/sign-in-app")
async def set_sign_in_app(server_id: str, body: SignInAppBody, p: Principal = Depends(scoped("tools:write")),
                          s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, Any]:
    """For a server whose sign-in doesn't let apps register themselves (GitHub's): the OAuth app the person made."""
    return await c.servers.set_sign_in_app(s, p.user_id, server_id, body.client_id, body.client_secret)


@router.delete("/servers/{server_id}", status_code=204)
async def delete_server(server_id: str, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = DB,
                        c: Container = Depends(container)) -> None:
    """DELETE /v1/tools/servers/{id}: remove a server, its tools and its sign-in."""
    await c.servers.remove(s, p.user_id, server_id)


@router.post("/openapi", status_code=201)
async def add_openapi(body: OpenApiBody, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = DB,
                      c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/tools/openapi: add every operation of an OpenAPI spec as tools."""
    models = await c.models.for_user(s, p.user_id)
    names = await c.onboarding.add_openapi(s, p.user_id, app=body.app, spec=body.spec, base_url=body.base_url,
                                           auth_ref=body.auth_ref, llm=models.llm, embedder=models.embedder)
    return {"added": names}


@router.get("/{tool_id}")
async def get_tool(tool_id: str, p: Principal = Depends(scoped("tools:read")), s: AsyncSession = DB,
                   c: Container = Depends(container)) -> dict[str, Any]:
    """One registry entry, as stored. Fixed hidden arguments stay out of it: imported tools can carry them."""
    row, card, mine = await c.catalog.entry(s, p.user_id, tool_id, admin="admin" in p.scopes)
    b = card.binding
    return {**_public(card), "shared": row.owner_id is None, "updated_at": row.updated_at, "can_remove": mine,
            "contract": contract_from_card(card) if mine and row.source == "contract" else None,
            "input_schema": card.input_schema, "output_schema": b.expected_output, "example_queries": card.example_queries,
            "kind": b.kind, "endpoint": b.endpoint, "method": b.method if b.kind == "http" else None, "auth_ref": b.auth_ref,
            "timeout_s": b.timeout_s, "retries": b.max_retries, "idempotent": b.idempotent, "undo_tool": b.saga.compensate_tool}

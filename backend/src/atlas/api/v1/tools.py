"""Tool catalog for the caller: list, search, enable/disable, register one endpoint, add MCP servers and OpenAPI specs."""
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import RateLimiter, container, db, limiter, scoped
from atlas.container import Container
from atlas.core.errors import Forbidden
from atlas.domain.models import Principal, ToolContract
from atlas.infra.db.repositories import McpServerRepo, ToolRepo
from atlas.services.onboarding import contract_from_card
from atlas.services.search.router import ToolRouter
from atlas.services.search.tool_index import card_from_row

router = APIRouter(prefix="/tools", tags=["tools"])


class McpBody(BaseModel):
    app: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    url: str = Field(max_length=500)
    auth_ref: str | None = Field(default=None, max_length=100)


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
async def list_tools(everything: bool = False, p: Principal = Depends(scoped("tools:read")), s: AsyncSession = Depends(db),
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
async def check_tool(body: ToolBody, p: Principal = Depends(scoped("tools:read")), s: AsyncSession = Depends(db),
                     c: Container = Depends(container)) -> dict[str, Any]:
    """A preview: the rules, the risk and the request this tool would make. Nothing is saved."""
    return await c.onboarding.review_tool(s, p.user_id, _contract(body, p), admin="admin" in p.scopes, shared=body.shared)


@router.post("", status_code=201)
async def register_tool(body: ToolBody, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = Depends(db),
                        c: Container = Depends(container)) -> dict[str, Any]:
    """Add one endpoint to the registry, or update it. See docs/TOOL_CONTRACT.md."""
    contract = _contract(body, p)
    models = await c.models.for_user(s, p.user_id)
    return await c.onboarding.register_tool(s, p.user_id, contract, admin="admin" in p.scopes, shared=body.shared,
                                            llm=models.llm, embedder=models.embedder)


@router.get("/search")
async def search_tools(q: str = Query(min_length=1, max_length=500), k: int = Query(8, ge=1, le=30),
                       p: Principal = Depends(scoped("tools:read")), s: AsyncSession = Depends(db),
                       c: Container = Depends(container)) -> list[dict[str, Any]]:
    models = await c.models.for_user(s, p.user_id)
    router_ = ToolRouter(session=s, index=c.index, tools=await c.catalog.toolset(s, p.user_id), embedder=models.embedder,
                         policy=await c.policies.engine_for(s, p.user_id), principal=p,
                         version=await c.catalog.version(s))
    return [_public(t) for t in await router_.search(q, k=k)]


@router.patch("/{tool_id}")
async def set_enabled(tool_id: str, body: EnableBody, p: Principal = Depends(scoped("tools:write")),
                      s: AsyncSession = Depends(db), c: Container = Depends(container)) -> dict[str, Any]:
    await c.catalog.set_enabled(s, p.user_id, tool_id, body.enabled)
    return {"id": tool_id, "enabled": body.enabled}


@router.delete("/{tool_id}", status_code=204)
async def remove_tool(tool_id: str, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = Depends(db),
                      c: Container = Depends(container)) -> None:
    await c.onboarding.remove_tool(s, p.user_id, tool_id, admin="admin" in p.scopes)


@router.get("/servers")
async def list_servers(p: Principal = Depends(scoped("tools:read")), s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return [{"id": r.id, "app": r.app, "url": r.url, "status": r.status, "error": r.error, "report": r.report}
            for r in await McpServerRepo(s, p.user_id).list()]


@router.post("/servers", status_code=202)
async def add_server(body: McpBody, wait: bool = False, p: Principal = Depends(scoped("tools:write")),
                     c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    await rl.check(p.user_id, "tools")
    async with c.db.session() as s:
        row = await c.onboarding.register_mcp_server(s, p.user_id, app=body.app, url=body.url, auth_ref=body.auth_ref)
        server_id = row.id
    await c.queue.enqueue({"type": "index_mcp", "key": f"mcp:{server_id}", "job_id": f"mcp:{server_id}",
                           "server_id": server_id, "principal": p.model_dump()}, wait=wait)
    async with c.db.session() as s:
        r = await McpServerRepo(s, p.user_id).get(server_id)
        return {"id": r.id, "app": r.app, "status": r.status, "error": r.error, "report": r.report}


@router.post("/servers/{server_id}/refresh", status_code=202)
async def refresh_server(server_id: str, wait: bool = False, p: Principal = Depends(scoped("tools:write")),
                         c: Container = Depends(container)) -> dict[str, str]:
    async with c.db.session() as s:
        await McpServerRepo(s, p.user_id).get(server_id)
    await c.queue.enqueue({"type": "index_mcp", "key": f"mcp:{server_id}", "server_id": server_id,
                           "principal": p.model_dump()}, wait=wait)
    return {"id": server_id, "status": "indexing"}


@router.delete("/servers/{server_id}", status_code=204)
async def delete_server(server_id: str, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = Depends(db),
                        c: Container = Depends(container)) -> None:
    await McpServerRepo(s, p.user_id).delete(server_id)
    await c.catalog.bump(s)


@router.post("/openapi", status_code=201)
async def add_openapi(body: OpenApiBody, p: Principal = Depends(scoped("tools:write")), s: AsyncSession = Depends(db),
                      c: Container = Depends(container)) -> dict[str, Any]:
    models = await c.models.for_user(s, p.user_id)
    names = await c.onboarding.add_openapi(s, p.user_id, app=body.app, spec=body.spec, base_url=body.base_url,
                                           auth_ref=body.auth_ref, llm=models.llm, embedder=models.embedder)
    return {"added": names}


@router.get("/{tool_id}")
async def get_tool(tool_id: str, p: Principal = Depends(scoped("tools:read")), s: AsyncSession = Depends(db)) -> dict[str, Any]:
    """One registry entry, as stored. Fixed hidden arguments stay out of it: imported tools can carry them."""
    row = await ToolRepo(s).get_visible(p.user_id, tool_id)
    card = card_from_row(row)
    admin = "admin" in p.scopes
    mine = row.source != "native" and (row.owner_id == p.user_id or (row.owner_id is None and admin))
    b = card.binding
    return {**_public(card), "shared": row.owner_id is None, "updated_at": row.updated_at, "can_remove": mine,
            "contract": contract_from_card(card) if mine and row.source == "contract" else None,
            "input_schema": card.input_schema, "output_schema": b.expected_output, "example_queries": card.example_queries,
            "kind": b.kind, "endpoint": b.endpoint, "method": b.method if b.kind == "http" else None, "auth_ref": b.auth_ref,
            "timeout_s": b.timeout_s, "retries": b.max_retries, "idempotent": b.idempotent, "undo_tool": b.saga.compensate_tool}

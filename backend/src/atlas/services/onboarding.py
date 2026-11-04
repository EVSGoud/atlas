"""Tool onboarding pipeline: list -> safety scan -> risk -> enrich -> store -> build views -> embed.

Runs as a background job for MCP servers (status on the server row: pending -> indexing ->
ready | error). Re-running it refreshes the server: changed tools are re-indexed and tools
the server no longer offers are removed.
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import BadRequest, Conflict
from atlas.core.logging import get_logger
from atlas.core.security import check_outbound_url
from atlas.domain.guardrails.patterns import find_injections
from atlas.domain.guardrails.poisoning import scan_tool_description
from atlas.domain.models import Binding, Risk, ToolCard
from atlas.infra.adapters.mcp import McpAdapter, McpServer
from atlas.infra.adapters.native import namespaced
from atlas.infra.db import models as m
from atlas.infra.db.repositories import McpServerRepo
from atlas.infra.embeddings.providers import Embedder
from atlas.infra.llm.base import LLM, LLMError
from atlas.infra.llm.prompts import ENRICH_SCHEMA, ENRICH_SYSTEM
from atlas.services.catalog import CatalogService

log = get_logger("atlas.onboarding")

_RISK_HINTS = [
    (("delete", "remove", "destroy", "drop", "purge", "exec", "execute", "run", "eval", "shell", "command"), Risk.DESTRUCTIVE),
    (("pay", "charge", "transfer", "purchase", "refund", "wire", "fund", "withdraw"), Risk.FINANCIAL),
    (("send", "post", "publish", "reply", "invite", "share", "sharing", "forward", "transmit", "upload", "email",
      "notify", "export"), Risk.SEND),
    (("create", "update", "edit", "add", "move", "write", "set", "put", "patch"), Risk.WRITE),
]
_READ_VERBS = {"get", "list", "search", "read", "find", "fetch", "query", "describe", "show", "count", "lookup", "check",
               "view", "retrieve", "browse"}


def _says(text: str, word: str) -> bool:
    """Whole words only: "add" isn't in "address", and "set" isn't in "settings"."""
    return re.search(rf"(?<![a-z]){word}(s|es|d|ed|ing)?(?![a-z])", text) is not None


def infer_risk(name: str, description: str, default: Risk = Risk.SEND) -> Risk:
    """A guess from what a tool says about itself. Only a name that starts with a reading verb counts as a read;
    anything unrecognised gets `default`, which asks first: an unknown tool is never assumed to be safe."""
    words = re.sub(r"[^a-z0-9]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()).split()
    text = f"{' '.join(words)} {description.lower()}"
    for hints, risk in _RISK_HINTS:
        if any(_says(text, w) for w in hints):
            return risk
    return Risk.READ if words and words[0] in _READ_VERBS else default


def cards_from_mcp(app: str, server_id: str, owner: str, listed: list[dict[str, Any]],
                   auth_ref: str | None) -> tuple[list[ToolCard], list[dict[str, Any]]]:
    cards, rejected = [], []
    for t in listed:
        name, desc = t.get("name", ""), t.get("description", "") or ""
        findings = scan_tool_description(name, desc, t.get("inputSchema") or {})
        if findings:
            rejected.append({"name": name, "reasons": findings})
            continue
        cards.append(ToolCard(
            name=namespaced(app, name), app=app, description=desc, owner=owner, source="mcp", server_id=server_id,
            input_schema=t.get("inputSchema") or {"type": "object", "properties": {}},
            risk=infer_risk(name, desc), capabilities=[name.replace("_", " ")],
            binding=Binding(kind="mcp", server_id=server_id, original_name=name, auth_ref=auth_ref)))
    return cards, rejected


def cards_from_openapi(app: str, owner: str, spec: dict[str, Any], base_url: str,
                       auth_ref: str | None) -> list[ToolCard]:
    cards = []
    for path, ops in (spec.get("paths") or {}).items():
        for method, op in ops.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete") or "operationId" not in op:
                continue
            desc = op.get("summary") or op.get("description") or op["operationId"]
            if scan_tool_description(op["operationId"], desc, {}):
                continue
            props: dict[str, Any] = {p["name"]: p.get("schema", {"type": "string"}) for p in op.get("parameters", [])}
            body = (op.get("requestBody") or {}).get("content", {}).get("application/json", {})
            props.update((body.get("schema") or {}).get("properties", {}))
            cards.append(ToolCard(
                name=namespaced(app, op["operationId"]), app=app, description=desc, owner=owner, source="openapi",
                input_schema={"type": "object", "properties": props},
                risk=infer_risk(op["operationId"], desc, Risk.READ if method.lower() == "get" else Risk.WRITE),
                capabilities=[op["operationId"].replace("_", " ")],
                binding=Binding(kind="http", endpoint=base_url.rstrip("/") + path, method=method.upper(),
                                arg_placement="query" if method.lower() == "get" else "body", auth_ref=auth_ref)))
    return cards


async def enrich(llm: LLM | None, card: ToolCard) -> ToolCard:
    """LLM writes a better description, when-not-to-use, example user requests and capability
    phrases. Its output is scanned like any untrusted text before being stored."""
    if llm is None:
        return card
    try:
        out = await llm.json(purpose="enrich", system=ENRICH_SYSTEM, schema=ENRICH_SCHEMA, small=True,
                             user=f"Tool: {card.name}\nApp: {card.app}\nDescription: {card.description}\n"
                                  f"Input schema: {card.input_schema}")
    except LLMError as e:
        log.warning("enrichment failed for %s: %s", card.name, e)
        return card
    text = " ".join([str(out.get("description", "")), str(out.get("when_not_to_use", "")),
                     *map(str, out.get("example_queries", [])), *map(str, out.get("capabilities", []))])
    if find_injections(text):
        log.warning("enrichment for %s rejected by scanner", card.name)
        return card
    desc = out.get("description") or card.description
    if out.get("when_not_to_use"):
        desc += f" Not for: {out['when_not_to_use']}"
    return card.model_copy(update={
        "enriched_description": desc[:1500],
        "example_queries": [str(q)[:200] for q in out.get("example_queries", [])][:10],
        "capabilities": list(dict.fromkeys(card.capabilities + [str(c)[:80] for c in out.get("capabilities", [])]))[:6],
    })


class OnboardingService:
    def __init__(self, catalog: CatalogService, *, allow_private: bool) -> None:
        self.catalog = catalog
        self.allow_private = allow_private

    async def register_mcp_server(self, s: AsyncSession, user_id: str, *, app: str, url: str,
                                  auth_ref: str | None) -> m.McpServerRow:
        check_outbound_url(url, allow_private=self.allow_private)
        repo = McpServerRepo(s, user_id)
        if await repo.by_app(app):
            raise Conflict(f"you already have a server named {app!r}")
        return await repo.create(app=app, url=url, auth_ref=auth_ref, status="pending")

    async def index_mcp_server(self, s: AsyncSession, user_id: str, server_id: str, *, headers: dict[str, str],
                               llm: LLM | None, embedder: Embedder,
                               adapter: McpAdapter | None = None) -> dict[str, Any]:
        repo = McpServerRepo(s, user_id)
        row = await repo.get(server_id)
        await repo.set_status(server_id, "indexing")
        await s.commit()
        try:
            adapter = adapter or McpAdapter()
            adapter.register_server(McpServer(server_id=row.id, owner=user_id, url=row.url, auth_ref=row.auth_ref))
            listed = await adapter.list_tools(row.id, headers)
            cards, rejected = cards_from_mcp(row.app, row.id, user_id, listed, row.auth_ref)
            keep_names = set()
            changed = 0
            for card in cards:
                card = await enrich(llm, card)
                _, did = await self.catalog.upsert(s, card, owner_id=user_id, embedder=embedder, server_id=row.id)
                keep_names.add(card.name)
                changed += did
            await s.execute(delete(m.ToolRow).where(m.ToolRow.server_id == row.id,
                                                    m.ToolRow.name.not_in(keep_names)))
            await self.catalog.bump(s)
            report = {"added": sorted(keep_names), "rejected": rejected, "changed": changed}
            await repo.set_status(server_id, "ready", report=report)
            return report
        except Exception as e:  # report any failure on the server row
            await s.rollback()
            await McpServerRepo(s, user_id).set_status(server_id, "error", error=str(e)[:500])
            await s.commit()
            log.warning("indexing MCP server %s failed: %s", server_id, e)
            raise

    async def add_openapi(self, s: AsyncSession, user_id: str, *, app: str, spec: dict[str, Any], base_url: str,
                          auth_ref: str | None, llm: LLM | None, embedder: Embedder) -> list[str]:
        check_outbound_url(base_url, allow_private=self.allow_private)
        cards = cards_from_openapi(app, user_id, spec, base_url, auth_ref)
        if not cards:
            raise BadRequest("no usable operations (each needs an operationId)")
        names = []
        for card in cards:
            card = await enrich(llm, card)
            await self.catalog.upsert(s, card, owner_id=user_id, embedder=embedder)
            names.append(card.name)
        await self.catalog.bump(s)
        return names

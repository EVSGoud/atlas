"""Tool registry backed by the database.

System tools (owner NULL) come from the native registry and are synced at startup.
User tools come from that user's MCP servers / OpenAPI specs and are visible only to them.
`toolset(user_id)` is the only way the rest of the system sees tools.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.domain.models import ToolCard, ToolSet
from atlas.infra.adapters.native import NativeRegistry
from atlas.infra.db.repositories import MetaRepo, ToolRepo
from atlas.infra.embeddings.providers import Embedder
from atlas.services.search.tool_index import ToolIndex, card_from_row

_SKIP_IN_DB = {"id", "owner", "version", "enabled", "server_id", "source"}


def card_payload(card: ToolCard) -> dict[str, Any]:
    """A tool card as stored in the database (without the fields the row itself holds)."""
    return card.model_dump(mode="json", exclude=_SKIP_IN_DB)


def _behaviour(card: dict[str, Any]) -> tuple[Any, ...]:
    """What a tool does, as opposed to how it's described (rewritten descriptions don't count)."""
    return card.get("risk"), card.get("input_schema"), card.get("binding")


class CatalogService:
    def __init__(self, index: ToolIndex) -> None:
        self.index = index
        self._cache: dict[str, tuple[int, ToolSet]] = {}

    async def version(self, s: AsyncSession) -> int:
        """The catalog's version: it goes up whenever any tool changes, so cached tool sets know they're stale."""
        return await MetaRepo(s).catalog_version()

    async def toolset(self, s: AsyncSession, user_id: str) -> ToolSet:
        """Every tool this person can see (built-in, shared and their own), cached until the catalog changes."""
        version = await self.version(s)
        hit = self._cache.get(user_id)
        if hit and hit[0] == version:
            return hit[1]
        rows = await ToolRepo(s).visible(user_id)
        ts = ToolSet(user_id, [card_from_row(r) for r in rows])
        self._cache[user_id] = (version, ts)
        return ts

    async def upsert(self, s: AsyncSession, card: ToolCard, *, owner_id: str | None, embedder: Embedder,
                     server_id: str | None = None) -> tuple[str, bool]:
        """Store a tool card, and index it for search if it changed. A change in what the tool does drops the grants
        given for the old one."""
        repo = ToolRepo(s)
        payload = card_payload(card)
        before = await repo.find(owner_id, card.name)
        if before and _behaviour(before.card) != _behaviour(payload):
            await repo.drop_grants(owner_id, card.name)      # "always allow" was said about the old tool
        row, changed = await repo.upsert(
            owner_id=owner_id, name=card.name, app=card.app, source=card.source,
            card=payload, schema_hash=card.schema_hash(), server_id=server_id)
        if changed:
            await self.index.index_tool(s, row.id, card, embedder)
        return row.id, changed

    async def sync_natives(self, s: AsyncSession, registry: NativeRegistry, embedder: Embedder) -> int:
        """Store the built-in tools from the native registry (at startup)."""
        changed = 0
        for card in registry.cards.values():
            _, did = await self.upsert(s, card, owner_id=None, embedder=embedder)
            changed += did
        if changed:
            await self.bump(s)
        return changed

    async def sync_shared(self, s: AsyncSession, cards: list[ToolCard], embedder: Embedder) -> int:
        """Add or update tools in the shared catalog (imported once, visible to every user;
        each user still needs their own credentials to call them)."""
        changed = 0
        for card in cards:
            _, did = await self.upsert(s, card, owner_id=None, embedder=embedder)
            changed += did
        if changed:
            await self.bump(s)
        return changed

    async def bump(self, s: AsyncSession) -> None:
        """Mark the catalog as changed: cached tool sets and search indexes are rebuilt."""
        await MetaRepo(s).bump_catalog()
        self._cache.clear()
        self.index.invalidate()

    async def set_enabled(self, s: AsyncSession, user_id: str, tool_id: str, enabled: bool) -> None:
        """Turn a tool on or off for one person."""
        await ToolRepo(s).set_user_enabled(user_id, tool_id, enabled)
        await self.bump(s)

    async def entry(self, s: AsyncSession, user_id: str, tool_id: str, *, admin: bool) -> tuple[Any, ToolCard, bool]:
        """One tool this person can see, as stored: its row, its card, and whether it's theirs to change (their own,
        or a shared one for an admin; never a built-in)."""
        row = await ToolRepo(s).get_visible(user_id, tool_id)
        mine = row.source != "native" and (row.owner_id == user_id or (row.owner_id is None and admin))
        return row, card_from_row(row), mine

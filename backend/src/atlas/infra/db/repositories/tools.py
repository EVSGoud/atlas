"""Tools and where they come from: MCP servers and the tool catalog."""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import NotFound
from atlas.infra.db import models as m
from atlas.infra.db.repositories._base import _Owned


class McpServerRepo(_Owned):
    async def list(self) -> list[m.McpServerRow]:
        """This person's MCP servers."""
        return list((await self.s.execute(select(m.McpServerRow).where(m.McpServerRow.user_id == self.user_id))).scalars())

    async def get(self, server_id: str) -> m.McpServerRow:
        """One of this person's servers. NotFound if it isn't theirs."""
        row = await self.s.get(m.McpServerRow, server_id)
        if row is None or row.user_id != self.user_id:
            raise NotFound("MCP server not found")
        return row

    async def by_app(self, app: str) -> m.McpServerRow | None:
        """This person's server with this app name, or None."""
        q = select(m.McpServerRow).where(m.McpServerRow.user_id == self.user_id, m.McpServerRow.app == app)
        return (await self.s.execute(q)).scalar_one_or_none()

    async def create(self, **fields: Any) -> m.McpServerRow:
        """Add a server for this person."""
        row = m.McpServerRow(user_id=self.user_id, **fields)
        self.s.add(row)
        await self.s.flush()
        return row

    async def set_status(self, server_id: str, status: str, error: str = "", report: dict | None = None) -> None:
        """Record a server's status (indexing, ready, needs_sign_in, error), the error, and the report of its tools."""
        row = await self.get(server_id)
        row.status, row.error, row.updated_at = status, error, time.time()
        if report is not None:
            row.report = report

    async def delete(self, server_id: str) -> None:
        """Delete one of this person's servers (its tools go with it)."""
        await self.s.delete(await self.get(server_id))


class ToolRepo:
    """System tools have owner_id NULL; user tools are only visible to their owner."""

    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def visible(self, user_id: str) -> list[m.ToolRow]:
        """The tools this person can see: built-in, shared and their own, minus the ones they turned off."""
        disabled = select(m.UserToolSetting.tool_id).where(m.UserToolSetting.user_id == user_id,
                                                           m.UserToolSetting.enabled.is_(False))
        q = (select(m.ToolRow)
             .where(or_(m.ToolRow.owner_id.is_(None), m.ToolRow.owner_id == user_id),
                    m.ToolRow.enabled.is_(True), m.ToolRow.id.not_in(disabled)))
        return list((await self.s.execute(q)).scalars())

    async def find(self, owner_id: str | None, name: str) -> m.ToolRow | None:
        """A tool by name, among an owner's tools (or the shared ones, for None)."""
        cond = m.ToolRow.owner_id.is_(None) if owner_id is None else m.ToolRow.owner_id == owner_id
        return (await self.s.execute(select(m.ToolRow).where(cond, m.ToolRow.name == name))).scalar_one_or_none()

    async def get_visible(self, user_id: str, tool_id: str) -> m.ToolRow:
        """A tool by id, if this person can see it. NotFound otherwise."""
        row = await self.s.get(m.ToolRow, tool_id)
        if row is None or row.owner_id not in (None, user_id):
            raise NotFound("tool not found")
        return row

    async def upsert(self, *, owner_id: str | None, name: str, app: str, source: str, card: dict[str, Any],
                     schema_hash: str, server_id: str | None = None) -> tuple[m.ToolRow, bool]:
        """Returns (row, changed). `changed` means views must be rebuilt."""
        row = await self.find(owner_id, name)
        if row is None:
            row = m.ToolRow(owner_id=owner_id, name=name, app=app, source=source, card=card,
                            schema_hash=schema_hash, server_id=server_id)
            self.s.add(row)
            await self.s.flush()
            return row, True
        changed = row.schema_hash != schema_hash or row.card != card
        if changed:
            row.card, row.schema_hash, row.version, row.updated_at = card, schema_hash, row.version + 1, time.time()
        return row, changed

    async def drop_grants(self, owner_id: str | None, name: str) -> None:
        """Drop the standing permissions given for a tool (it changed what it does)."""
        q = delete(m.GrantRow).where(or_(m.GrantRow.tool == name, m.GrantRow.tool.startswith(f"{name}#")))
        await self.s.execute(q if owner_id is None else q.where(m.GrantRow.user_id == owner_id))

    async def delete_for_server(self, server_id: str) -> None:
        """Delete every tool of a server."""
        await self.s.execute(delete(m.ToolRow).where(m.ToolRow.server_id == server_id))

    async def set_user_enabled(self, user_id: str, tool_id: str, enabled: bool) -> None:
        """Turn a tool on or off for this person."""
        await self.get_visible(user_id, tool_id)
        row = await self.s.get(m.UserToolSetting, (user_id, tool_id))
        if row is None:
            self.s.add(m.UserToolSetting(user_id=user_id, tool_id=tool_id, enabled=enabled))
        else:
            row.enabled = enabled

    # ---- views + embeddings ----
    async def replace_views(self, tool_id: str, views: list[tuple[str, str]]) -> list[m.ToolView]:
        """Replace the texts a tool is found by."""
        await self.s.execute(delete(m.ToolView).where(m.ToolView.tool_id == tool_id))
        rows = [m.ToolView(tool_id=tool_id, kind=k, text=t) for k, t in views]
        self.s.add_all(rows)
        await self.s.flush()
        return rows

    async def views_for(self, tool_ids: list[str]) -> list[m.ToolView]:
        """The texts these tools are found by."""
        if not tool_ids:
            return []
        return list((await self.s.execute(select(m.ToolView).where(m.ToolView.tool_id.in_(tool_ids)))).scalars())

    async def missing_embeddings(self, tool_ids: list[str], space: str) -> list[m.ToolView]:
        """These tools' texts that have no embedding yet in this embedding space."""
        have = select(m.ToolViewEmbedding.view_id).where(m.ToolViewEmbedding.space == space)
        q = select(m.ToolView).where(m.ToolView.tool_id.in_(tool_ids), m.ToolView.id.not_in(have))
        return list((await self.s.execute(q)).scalars())

    async def add_embeddings(self, space: str, items: list[tuple[str, list[float]]]) -> None:
        """Store embeddings for tool texts, in one embedding space."""
        self.s.add_all([m.ToolViewEmbedding(view_id=v, space=space, vector=vec) for v, vec in items])
        await self.s.flush()

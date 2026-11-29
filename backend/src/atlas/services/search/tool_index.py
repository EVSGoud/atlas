"""Multi-view tool index with hybrid search.

Each tool gets several searchable *views* (its description, each example query, each
capability phrase, its parameters). Every view has a BM25 entry and an embedding in the
user's embedding space. A query is matched against views; scores collapse to the tool by
best view; BM25 and vector rankings are fused with reciprocal rank fusion.

Vectors: pgvector cosine distance inside Postgres (cloud) or numpy in-process (SQLite).
"""
from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

import numpy as np
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.domain.models import ToolCard, ToolSet
from atlas.infra.db import models as m
from atlas.infra.db.repositories import ToolRepo
from atlas.infra.embeddings.providers import Embedder
from atlas.services.search.bm25 import BM25Index

MAX_VIEWS_PER_TOOL = 24


def build_views(card: ToolCard) -> list[tuple[str, str]]:
    """The texts a tool is found by, each embedded on its own: its description, each example request and each capability."""
    words = card.name.split("__", 1)[-1].replace("_", " ")
    desc = card.enriched_description or card.description
    views = [("description", f"{card.app} {words}: {desc}")]
    views += [("example", q) for q in card.example_queries[:10]]
    views += [("capability", c) for c in card.capabilities[:6]]
    params = card.input_schema.get("properties") or {}
    if params:
        parts = [f"{k} {v.get('description', '')}".strip() for k, v in params.items() if isinstance(v, dict)]
        views.append(("params", f"{words} parameters: " + ", ".join(parts)))
    return [(k, t[:1000]) for k, t in views if t.strip()][:MAX_VIEWS_PER_TOOL]


def rrf(*rankings: list[str], k: int = 60) -> dict[str, float]:
    """Reciprocal rank fusion: merge several best-first rankings into one score per item."""
    fused: dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for rank, key in enumerate(ranking):
            fused[key] += 1.0 / (k + rank + 1)
    return fused


class ToolIndex:
    def __init__(self, is_postgres: bool) -> None:
        self.is_postgres = is_postgres
        self._bm25: dict[tuple[str, int], tuple[BM25Index, dict[str, str]]] = {}   # (user, version)
        self._vectors: dict[tuple[str, int], tuple[list[str], np.ndarray]] = {}   # (space, version)

    # ---------------------------------------------------------------- write
    async def index_tool(self, s: AsyncSession, tool_id: str, card: ToolCard, embedder: Embedder) -> int:
        """Store a tool's views and their embeddings, replacing the old ones."""
        views = await ToolRepo(s).replace_views(tool_id, build_views(card))
        vectors = await embedder.embed([v.text for v in views], "document")
        await ToolRepo(s).add_embeddings(embedder.space, [(v.id, vec) for v, vec in zip(views, vectors)])
        self.invalidate()
        return len(views)

    async def ensure_space(self, s: AsyncSession, tool_ids: list[str], embedder: Embedder) -> int:
        """Embed any visible views not yet embedded in this space (lazy backfill when a user
        brings a new embedding model, or after system tools change)."""
        missing = await ToolRepo(s).missing_embeddings(tool_ids, embedder.space)
        if missing:
            vectors = await embedder.embed([v.text for v in missing], "document")
            await ToolRepo(s).add_embeddings(embedder.space, [(v.id, vec) for v, vec in zip(missing, vectors)])
            self._vectors = {k: v for k, v in self._vectors.items() if k[0] != embedder.space}
        return len(missing)

    # ---------------------------------------------------------------- read
    async def search(self, s: AsyncSession, tools: ToolSet, query: str, embedder: Embedder, *,
                     version: int, k: int = 8, boost_apps: set[str] | None = None,
                     allowed: set[str] | None = None) -> list[ToolCard]:
        """The tools that best match a query: keyword and vector rankings fused, views collapsed to tools, apps the chat
        uses boosted."""
        cards = [c for c in tools.all() if c.id and (allowed is None or c.name in allowed)]
        if not cards or not query.strip():
            return []
        by_id = {c.id: c for c in cards if c.id}
        tool_ids = list(by_id)
        await self.ensure_space(s, tool_ids, embedder)

        lexical = await self._bm25_rank(s, tools.user_id, tool_ids, query, version)
        semantic = await self._vector_rank(s, tool_ids, query, embedder, version)
        fused = rrf(lexical, semantic)
        for tid in list(fused):
            if boost_apps and by_id[tid].app in boost_apps:
                fused[tid] *= 1.25
        ranked = sorted(fused, key=lambda t: fused[t], reverse=True)
        return [by_id[t] for t in ranked[:k]]

    async def _bm25_rank(self, s: AsyncSession, user_id: str, tool_ids: list[str], query: str,
                         version: int) -> list[str]:
        key = (user_id, version)
        if key not in self._bm25:
            index, owner = BM25Index(), {}
            for v in await ToolRepo(s).views_for(tool_ids):
                index.upsert(v.id, v.text)
                owner[v.id] = v.tool_id
            self._bm25 = {kk: vv for kk, vv in self._bm25.items() if kk[0] != user_id}   # drop stale versions
            self._bm25[key] = (index, owner)
        index, owner = self._bm25[key]
        best: dict[str, float] = {}
        for view_id, score in index.search(query, k=200):
            tid = owner.get(view_id)
            if tid in tool_ids:
                best[tid] = max(best.get(tid, 0.0), score)
        return sorted(best, key=lambda t: best[t], reverse=True)

    async def _vector_rank(self, s: AsyncSession, tool_ids: list[str], query: str, embedder: Embedder,
                           version: int) -> list[str]:
        q = (await embedder.embed([query], "query"))[0]
        if self.is_postgres:
            rows = (await s.execute(text(
                "SELECT v.tool_id, MIN(e.vector <=> CAST(:q AS vector)) AS dist "
                "FROM tool_view_embeddings e JOIN tool_views v ON v.id = e.view_id "
                "WHERE e.space = :space AND v.tool_id = ANY(:ids) "
                "GROUP BY v.tool_id ORDER BY dist LIMIT 60"),
                {"q": json.dumps(q), "space": embedder.space, "ids": tool_ids})).all()
            return [r[0] for r in rows]
        ids, mat = await self._space_matrix(s, embedder.space, version)
        if not ids:
            return []
        qv = np.asarray(q, dtype=np.float32)
        qv /= (np.linalg.norm(qv) or 1.0)
        sims = mat @ qv
        best: dict[str, float] = {}
        wanted = set(tool_ids)
        for tool_id, sim in zip(ids, sims):
            if tool_id in wanted and sim > best.get(tool_id, -2.0):
                best[tool_id] = float(sim)
        return sorted(best, key=lambda t: best[t], reverse=True)[:60]

    async def _space_matrix(self, s: AsyncSession, space: str, version: int) -> tuple[list[str], np.ndarray]:
        key = (space, version)
        if key not in self._vectors:
            rows = (await s.execute(
                select(m.ToolView.tool_id, m.ToolViewEmbedding.vector)
                .join(m.ToolViewEmbedding, m.ToolViewEmbedding.view_id == m.ToolView.id)
                .where(m.ToolViewEmbedding.space == space))).all()
            ids = [r[0] for r in rows]
            mat = np.asarray([r[1] for r in rows], dtype=np.float32) if rows else np.zeros((0, 1), np.float32)
            if len(rows):
                mat /= np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-9)
            self._vectors = {kk: vv for kk, vv in self._vectors.items() if kk[0] != space}
            self._vectors[key] = (ids, mat)
        return self._vectors[key]

    def invalidate(self) -> None:
        """Drop the in-memory indexes; they're rebuilt on the next search."""
        self._bm25.clear()
        self._vectors.clear()


def card_from_row(row: m.ToolRow) -> ToolCard:
    """A tool card from its database row."""
    data: dict[str, Any] = dict(row.card)
    data.update(id=row.id, owner=row.owner_id or "system", version=row.version, enabled=row.enabled,
                server_id=row.server_id, source=row.source)
    return ToolCard.model_validate(data)

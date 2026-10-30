"""Tool router: capability/query -> ranked ToolCards, filtered by permission.

Hybrid search: BM25 always; an optional embedder adds vector search, fused with
reciprocal rank fusion (RRF). Session signals boost tools already used this session.
"""
from __future__ import annotations

from typing import Callable, Protocol

from atlas.models import Principal, ToolCard
from atlas.registry.catalog import Catalog
from atlas.router.bm25 import BM25Index


class Embedder(Protocol):
    def search(self, query: str, allowed: set[str], k: int) -> list[tuple[str, float]]: ...
    def upsert(self, doc_id: str, text: str) -> None: ...


def rrf(*rankings: list[tuple[str, float]], k: int = 60) -> list[tuple[str, float]]:
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, (doc_id, _) in enumerate(ranking):
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank + 1)
    return sorted(fused.items(), key=lambda kv: kv[1], reverse=True)


class ToolRouter:
    def __init__(self, catalog: Catalog, *, policy_filter: Callable[[Principal, ToolCard], bool],
                 embedder: Embedder | None = None) -> None:
        self.catalog = catalog
        self.policy_filter = policy_filter
        self.embedder = embedder
        self.bm25 = BM25Index()
        for card in catalog.all():
            self._index(card)
        catalog.on_change(self._index)

    def _key(self, card: ToolCard) -> str:
        return f"{card.owner}:{card.name}"

    def _index(self, card: ToolCard) -> None:
        self.bm25.upsert(self._key(card), card.search_text())
        if self.embedder:
            self.embedder.upsert(self._key(card), card.search_text())

    def search(self, principal: Principal, query: str, *, k: int = 8,
               boost_apps: set[str] | None = None, min_score: float = 0.0) -> list[ToolCard]:
        visible = {self._key(c): c for c in self.catalog.visible_to(principal.user_id)
                   if self.policy_filter(principal, c)}
        allowed = set(visible)
        ranked = self.bm25.search(query, allowed=allowed, k=30)
        if self.embedder:
            ranked = rrf(ranked, self.embedder.search(query, allowed, 30))
        out: list[tuple[ToolCard, float]] = []
        for key, score in ranked:
            if score < min_score:
                continue
            card = visible[key]
            if boost_apps and card.app in boost_apps:
                score *= 1.25
            out.append((card, score))
        out.sort(key=lambda cs: cs[1], reverse=True)
        return [c for c, _ in out[:k]]

    def best(self, principal: Principal, capability: str, **kw) -> ToolCard | None:
        hits = self.search(principal, capability, k=1, **kw)
        return hits[0] if hits else None

    def resolve_capability(self, principal: Principal, capability: str, intent: str = "",
                           boost_apps: set[str] | None = None) -> ToolCard | None:
        """Bind a planner capability to a tool. The planner picked the capability from the
        menu, so an exact capability match wins; otherwise fall back to ranked search."""
        want = capability.strip().lower()
        exact = [c for c in self.catalog.visible_to(principal.user_id)
                 if want and want in (x.lower() for x in c.capabilities) and self.policy_filter(principal, c)]
        if exact:
            if len(exact) > 1:   # several tools offer it: let search over capability + intent decide
                ranked = self.search(principal, f"{capability} {intent}", k=len(exact) + 10, boost_apps=boost_apps)
                for c in ranked:
                    if c in exact:
                        return c
            return exact[0]
        return self.best(principal, f"{capability} {capability} {intent}", boost_apps=boost_apps)

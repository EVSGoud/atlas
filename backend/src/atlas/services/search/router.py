"""Per-user tool router: semantic discovery over one user's ToolSet, permission-filtered."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.domain.models import Principal, ToolCard, ToolSet
from atlas.domain.policy import PolicyEngine
from atlas.infra.embeddings.providers import Embedder
from atlas.services.search.bm25 import tokenize
from atlas.services.search.tool_index import ToolIndex


def card_terms(card: ToolCard) -> set[str]:
    """The words a tool can be found by: its name, descriptions, capabilities and example requests."""
    text = " ".join([card.name.replace("__", " ").replace("_", " "), card.description, card.enriched_description,
                     *card.capabilities, *card.example_queries])
    return set(tokenize(text))


class ToolRouter:
    def __init__(self, *, session: AsyncSession, index: ToolIndex, tools: ToolSet, embedder: Embedder,
                 policy: PolicyEngine, principal: Principal, version: int) -> None:
        self.s, self.index, self.tools, self.embedder = session, index, tools, embedder
        self.policy, self.principal, self.version = policy, principal, version
        self._offerable = {c.name for c in tools.all() if policy.can_offer(principal, c)}

    def offerable(self, card: ToolCard) -> bool:
        """Whether this person's rules let this tool be offered to the planner."""
        return card.name in self._offerable

    async def search(self, query: str, *, k: int = 8, boost_apps: set[str] | None = None) -> list[ToolCard]:
        """The tools that best fit a query (keywords plus meaning), among those that may be offered."""
        return await self.index.search(self.s, self.tools, query, self.embedder, version=self.version, k=k,
                                       boost_apps=boost_apps, allowed=self._offerable)

    async def search_including_blocked(self, query: str, *, k: int = 5) -> list[ToolCard]:
        """Every tool this user has, even ones their policy hides. Only used to explain a refusal."""
        return await self.index.search(self.s, self.tools, query, self.embedder, version=self.version, k=k)

    async def best(self, query: str, **kw) -> ToolCard | None:  # type: ignore[no-untyped-def]
        """The single best tool for a query, or None."""
        hits = await self.search(query, k=1, **kw)
        return hits[0] if hits else None

    async def resolve_capability(self, capability: str, intent: str = "", boost_apps: set[str] | None = None,
                                 within: set[str] | None = None) -> ToolCard | None:
        """Bind a planner capability to a tool, or None when it's a gap.

        An exact capability match wins. Otherwise semantic search over the whole registry decides,
        and the result only counts if it is on the menu the planner saw (`within`) and shares at
        least one real word with the request: a better tool off the menu means the planner should
        see it first, and nearest-but-unrelated must never bind silently."""
        want = capability.strip().lower()
        named = (self.tools.get(capability.strip()) or self.tools.get(want)) if want else None   # a tool's own name
        if named and named.name in self._offerable and (within is None or named.name in within):
            return named
        exact = [c for c in self.tools.all() if want and c.name in self._offerable
                 and (within is None or c.name in within) and want in (x.lower() for x in c.capabilities)]
        if len(exact) == 1:
            return exact[0]
        ranked = await self.search(f"{capability}. {intent}".strip(" ."), k=max(len(exact), 1) + 10,
                                   boost_apps=boost_apps)
        if exact:
            return next((c for c in ranked if c in exact), exact[0])
        if not ranked:
            return None
        top = ranked[0]
        if within is not None and top.name not in within:
            return None
        if not set(tokenize(capability)) & card_terms(top):      # the short phrase, not the chatty intent
            return None
        return top

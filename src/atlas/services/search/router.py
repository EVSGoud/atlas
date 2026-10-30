"""Per-user tool router: semantic discovery over one user's ToolSet, permission-filtered."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.domain.models import Principal, ToolCard, ToolSet
from atlas.domain.policy import PolicyEngine
from atlas.infra.embeddings.providers import Embedder
from atlas.services.search.tool_index import ToolIndex


class ToolRouter:
    def __init__(self, *, session: AsyncSession, index: ToolIndex, tools: ToolSet, embedder: Embedder,
                 policy: PolicyEngine, principal: Principal, version: int) -> None:
        self.s, self.index, self.tools, self.embedder = session, index, tools, embedder
        self.policy, self.principal, self.version = policy, principal, version
        self._offerable = {c.name for c in tools.all() if policy.can_offer(principal, c)}

    def offerable(self, card: ToolCard) -> bool:
        return card.name in self._offerable

    async def search(self, query: str, *, k: int = 8, boost_apps: set[str] | None = None) -> list[ToolCard]:
        return await self.index.search(self.s, self.tools, query, self.embedder, version=self.version, k=k,
                                       boost_apps=boost_apps, allowed=self._offerable)

    async def best(self, query: str, **kw) -> ToolCard | None:  # type: ignore[no-untyped-def]
        hits = await self.search(query, k=1, **kw)
        return hits[0] if hits else None

    async def resolve_capability(self, capability: str, intent: str = "",
                                 boost_apps: set[str] | None = None) -> ToolCard | None:
        """Bind a planner capability to a tool. The planner picked the capability from the
        menu, so an exact capability match wins; otherwise semantic search decides."""
        want = capability.strip().lower()
        exact = [c for c in self.tools.all()
                 if want and c.name in self._offerable and want in (x.lower() for x in c.capabilities)]
        if len(exact) == 1:
            return exact[0]
        ranked = await self.search(f"{capability}. {intent}".strip(" ."), k=max(len(exact), 1) + 10,
                                   boost_apps=boost_apps)
        if exact:
            for c in ranked:
                if c in exact:
                    return c
            return exact[0]
        return ranked[0] if ranked else None

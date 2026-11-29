"""Discovery benchmark: for realistic requests, where does the right tool land in a registry search?

    hit@1    the top result is right
    hit@5    in the first five
    hit@12   in the first twelve (the old menu size, kept as the comparison point; the menu is now 25)
    MRR      mean reciprocal rank (1.0 = always first)

A miss beyond 12 isn't fatal (scope expansion searches again with the planner's words for the
gap), but every miss is a description or embedding problem worth reading.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.infra.embeddings.providers import Embedder
from atlas.services.catalog import CatalogService
from atlas.services.search.tool_index import ToolIndex


def default_cases() -> list[dict[str, Any]]:
    """The built-in benchmark requests, each with the tool that should be found."""
    return json.loads(resources.files("atlas.integrations").joinpath("discovery_cases.json").read_text(encoding="utf-8"))


def load_cases(path: Path | None) -> list[dict[str, Any]]:
    """Benchmark cases from a file, or the built-in ones."""
    return json.loads(path.read_text(encoding="utf-8")) if path else default_cases()


@dataclass
class Result:
    space: str
    cases: int = 0
    hit1: int = 0
    hit5: int = 0
    hit12: int = 0
    rr: float = 0.0
    misses: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)       # cases whose expected tools aren't in this catalog
    seconds: float = 0.0

    def summary(self) -> dict[str, Any]:
        """The scores: how often the right tool came first, in the top 5 and top 12, and the mean reciprocal rank."""
        n = max(self.cases, 1)
        return {"embedding": self.space, "cases": self.cases, "hit@1": round(self.hit1 / n, 3),
                "hit@5": round(self.hit5 / n, 3), "hit@12": round(self.hit12 / n, 3), "MRR": round(self.rr / n, 3),
                "skipped": len(self.skipped), "seconds": round(self.seconds, 1)}


async def run(s: AsyncSession, catalog: CatalogService, index: ToolIndex, embedder: Embedder,
              cases: list[dict[str, Any]], user_id: str = "benchmark", depth: int = 30) -> Result:
    """Run the benchmark: search the registry for each request and score where the right tool lands."""
    t0 = time.time()
    tools = await catalog.toolset(s, user_id)
    names = {c.name for c in tools.all()}
    version = await catalog.version(s)
    res = Result(space=embedder.space)
    for case in cases:
        expect = set(case["expect"])
        if not expect & names:
            res.skipped.append(case["request"])
            continue
        hits = [c.name for c in await index.search(s, tools, case["request"], embedder, version=version, k=depth)]
        rank = next((i + 1 for i, n in enumerate(hits) if n in expect), None)
        res.cases += 1
        if rank:
            res.rr += 1 / rank
            res.hit1 += rank == 1
            res.hit5 += rank <= 5
            res.hit12 += rank <= 12
        if not rank or rank > 5:
            res.misses.append({"request": case["request"], "expect": sorted(expect), "rank": rank, "got": hits[:3]})
    res.seconds = time.time() - t0
    return res

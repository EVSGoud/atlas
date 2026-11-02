"""The discovery benchmark itself, on the vendored ACI apps with the offline embedder."""
from pathlib import Path

from atlas.container import Container
from atlas.core.config import Settings
from atlas.infra.embeddings.providers import HashingEmbedder
from atlas.integrations import aci, benchmark

APPS = Path(__file__).resolve().parents[1] / "fixtures" / "aci" / "apps"
CASES = [
    {"request": "what are the top stories on Hacker News", "expect": ["hackernews__top_stories_get"]},
    {"request": "find research papers about the modality gap", "expect": ["arxiv__search_papers"]},
    {"request": "who starred our repository", "expect": ["github__list_stargazers"]},
    {"request": "book a flight to Goa", "expect": ["travel__book_flight"]},          # not in this catalog
]


async def test_benchmark_scores_and_reports_misses(db_url, tmp_path):
    c = Container(Settings(mode="local", single_user=False, data_dir=tmp_path, database_url=db_url))
    async with c.db.session() as s:
        await c.catalog.sync_shared(s, aci.load(APPS).cards, HashingEmbedder())
        await s.commit()
        res = await benchmark.run(s, c.catalog, c.index, HashingEmbedder(), CASES)
    await c.db.dispose()
    summary = res.summary()
    assert summary["cases"] == 3 and summary["skipped"] == 1
    assert summary["hit@12"] == 1.0 and 0 < summary["MRR"] <= 1
    assert len(benchmark.default_cases()) == 60                      # the shipped cases load as package data

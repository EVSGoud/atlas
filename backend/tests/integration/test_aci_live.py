"""Imported ACI tools called for real, through the whole stack: import into the shared catalog ->
chat -> plan -> scope expansion -> bind -> HTTP adapter -> the vendor's public API. Only the
planner's answers are scripted. Needs internet; run with: pytest -m network
"""
from pathlib import Path

import httpx
import pytest

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.container import Container
from atlas.core.config import Settings
from atlas.infra.embeddings.providers import HashingEmbedder
from atlas.infra.llm.base import ScriptedLLM
from atlas.integrations import aci
from tests.conftest import signup

pytestmark = pytest.mark.network
APPS = Path(__file__).resolve().parents[1] / "fixtures" / "aci" / "apps"


@pytest.fixture
async def app(db_url, tmp_path):
    settings = Settings(mode="local", single_user=False, data_dir=tmp_path, database_url=db_url, tool_budget=1)  # one tool
    c = Container(settings, retry_delay=0.0)
    await c.startup()
    report = aci.load(APPS, {"hackernews", "arxiv", "github"})
    async with c.db.session() as s:
        await c.catalog.sync_shared(s, report.cards, HashingEmbedder())
        await s.commit()
    application = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://127.0.0.1") as http:
        yield c, http
    await c.shutdown()


async def chat(c, http, request, *plans):
    llm = ScriptedLLM({"plan": list(plans)})
    c.models.llm_override = lambda uid: llm
    me = await signup(http, "me@x.io")
    body = (await http.post("/v1/chat?wait=true", json={"session_id": "s1", "message": request},
                            headers=me["headers"])).json()
    trace = (await http.get(f"/v1/runs/{body['run_id']}/trace", headers=me["headers"])).json()
    return body, trace, me


async def test_top_hacker_news_story_is_fetched_live(app):
    c, http = app
    plan = {"needs": [], "goal": "today's top Hacker News story", "nodes": [
        {"id": "n1", "type": "tool", "capability": "top stories get"},
        {"id": "n2", "type": "tool", "capability": "item get", "deps": ["n1"], "args": {"id": "${n1[0]}"}}]}
    body, trace, me = await chat(c, http, "What's the top story on Hacker News right now?", plan, dict(plan))
    assert body["status"] == "done", body
    assert [n["tool"] for n in body["plan"]] == ["hackernews__top_stories_get", "hackernews__item_get"]
    calls = [e for e in trace if e["event"] == "call_ok"]
    assert [e["tool"] for e in calls] == ["hackernews__top_stories_get", "hackernews__item_get"]
    run = (await http.get(f"/v1/runs/{body['run_id']}", headers=me["headers"])).json()
    assert run["status"] == "done" and body["tool_calls"] == 2


async def test_arxiv_search_returns_real_papers(app):
    c, http = app
    plan = {"needs": [], "goal": "find the modality gap paper", "nodes": [
        {"id": "n1", "type": "tool", "capability": "search papers",
         "args": {"search_query": 'ti:"modality gap" AND ti:contrastive', "max_results": 3}}]}
    body, trace, _ = await chat(c, http, "Find the paper about the modality gap in contrastive learning", plan, dict(plan))
    assert body["status"] == "done", body
    assert body["plan"][0]["tool"] == "arxiv__search_papers"
    assert any(e["event"] == "call_ok" for e in trace)


async def test_github_tool_asks_to_connect_before_calling(app):
    c, http = app
    plan = {"needs": [], "goal": "who starred aci", "nodes": [
        {"id": "n1", "type": "tool", "capability": "list stargazers",
         "args": {"owner": "aipotheosis-labs", "repo": "aci", "per_page": 3}}]}
    body, _, _ = await chat(c, http, "Who has starred the aipotheosis-labs/aci repo?", plan, dict(plan))
    assert body["status"] == "waiting" and body["pending"]["kind"] == "connect", body
    assert body["pending"]["apps"] == ["github"] and body.get("tool_calls", 0) == 0   # nothing called without a token

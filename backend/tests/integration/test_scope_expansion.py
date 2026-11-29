"""Scope expansion: the planner starts from a tiny menu (the two pinned demo tools), so anything
else has to be found in the registry. Real API, database, registry search, policy and executor;
only the planner's answers are scripted.

    declared gap  -> registry search -> tool joins the menu -> second plan binds it -> runs
    silent gap    -> an off-menu capability is NOT bound to the nearest menu tool; it's expanded
    out of scope  -> nothing fits after expansion -> honest answer with the closest alternatives
    blocked       -> a matching tool exists but the user's rule hides it -> the answer says so
    unrelated     -> a nearest-but-unrelated tool never binds silently
"""
from collections.abc import AsyncIterator

import httpx
import pytest

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.container import Container
from atlas.core.config import Settings
from atlas.domain.models import Risk
from atlas.infra.db.repositories import PolicyRepo
from atlas.infra.llm.base import ScriptedLLM
from examples.flight_delay.world import seed_user
from tests.conftest import signup

converted: list[str] = []


def register_extra(container):  # type: ignore[no-untyped-def]
    """Registry tools that are NOT on the starting menu."""
    reg = container.natives

    @reg.tool("docs", "pdf_to_word", "Convert a PDF into an editable Word document.",
              capabilities=["convert pdf to word"], risk=Risk.WRITE,
              example_queries=["make this pdf editable", "turn the agenda into a docx"])
    async def pdf_to_word(path: str):
        converted.append(path)
        return {"docx": path.replace(".pdf", ".docx")}

    @reg.tool("files", "shred", "Permanently shred a file so it can never be recovered.",
              capabilities=["shred a file permanently"], risk=Risk.DESTRUCTIVE,
              example_queries=["securely destroy this file", "shred my old tax return"])
    async def shred(path: str):
        return {"shredded": path}

    @reg.tool("weather", "forecast", "Weather forecast for a city.", capabilities=["weather forecast"],
              example_queries=["will it rain tomorrow in Pune"])
    async def forecast(city: str):
        return {"city": city, "rain": False}


SEARCH = {"id": "n1", "type": "tool", "capability": "search email", "args": {"query": "agenda"}}
CONVERT = {"id": "n2", "type": "tool", "capability": "convert pdf to word", "deps": ["n1"], "args": {"path": "agenda.pdf"}}


@pytest.fixture
async def app(db_url, tmp_path) -> AsyncIterator[tuple[Container, httpx.AsyncClient]]:
    settings = Settings(mode="local", single_user=False, data_dir=tmp_path, database_url=db_url, tool_budget=2)  # 2 pinned
    c = Container(settings, plugins=["examples.flight_delay.world", "tests.integration.test_scope_expansion:register_extra"],
                  retry_delay=0.0)
    await c.startup()
    application = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://127.0.0.1") as http:
        yield c, http
    await c.shutdown()


async def run(c, http, request: str, *plans: dict, deny: list[str] | None = None):
    llm = ScriptedLLM({"plan": list(plans)})
    c.models.llm_override = lambda uid: llm
    me = await signup(http, "me@x.io")
    await seed_user(c, me["user_id"])
    for pattern in deny or []:
        async with c.db.session() as s:
            await PolicyRepo(s, me["user_id"]).add_rule({"tool": pattern, "effect": "deny", "reason": "not on this laptop"})
    body = (await http.post("/v1/chat?wait=true", json={"session_id": "s1", "message": request},
                            headers=me["headers"])).json()
    trace = (await http.get(f"/v1/runs/{body['run_id']}/trace", headers=me["headers"])).json()
    return body, trace, llm


async def test_declared_gap_is_found_in_the_registry_and_used(app):
    c, http = app
    converted.clear()
    first = {"needs": [{"outcome": "the agenda as an editable Word document", "tool": "none"}],
             "goal": "editable agenda", "nodes": [SEARCH]}
    second = {"needs": [], "goal": "editable agenda", "nodes": [SEARCH, CONVERT]}
    body, trace, llm = await run(c, http, "Find the agenda PDF and make it editable", first, second)
    assert body["status"] == "done", body
    assert {n["id"]: n["tool"] for n in body["plan"]} == {"n1": "gmail__search_messages", "n2": "docs__pdf_to_word"}
    assert "docs__pdf_to_word" in body["discovery"]["added"] and converted == ["agenda.pdf"]
    assert "convert pdf to word" not in llm.log[0]["user"] and "convert pdf to word" in llm.log[1]["user"]
    assert any(e["event"] == "discovery" for e in trace) and body["llm_calls"] == 2


async def test_off_menu_capability_is_expanded_not_bound_to_the_nearest_menu_tool(app):
    c, http = app
    converted.clear()
    plan = {"needs": [], "goal": "editable agenda", "nodes": [SEARCH, CONVERT]}            # names it without declaring a gap
    body, _, llm = await run(c, http, "Find the agenda PDF and make it editable", plan, dict(plan))
    assert body["status"] == "done", body
    assert body["discovery"]["gaps"][0]["need"] == "convert pdf to word"
    assert [n["tool"] for n in body["plan"]] == ["gmail__search_messages", "docs__pdf_to_word"]
    assert len(llm.log) == 2


async def test_no_tool_yet_gets_an_honest_answer_after_looking_further(app):
    c, http = app
    gap = {"needs": [{"outcome": "a table for two booked at 8pm", "tool": "none"}], "goal": "book a table", "nodes": []}
    body, _, llm = await run(c, http, "Book me a table for two at 8pm", gap, dict(gap))
    assert body["status"] == "out_of_scope", body
    assert body["reply"].startswith("I can't do all of this yet") and "a table for two booked at 8pm" in body["reply"]
    assert len(llm.log) == 2                                                  # it did look further once
    assert body["missing"][0]["closest"]                                       # and offers what's nearest
    assert "plan" not in body and body.get("tool_calls") is None


async def test_never_possible_looks_once_more_then_says_so_plainly(app):
    c, http = app
    never = {"needs": [{"outcome": "the rent paid", "tool": "none"}], "goal": "pay rent", "nodes": [],
             "out_of_scope": "Atlas doesn't move money"}
    body, _, llm = await run(c, http, "Pay my rent", never, dict(never))
    assert body["status"] == "out_of_scope", body
    assert body["reply"] == "I can't do this: Atlas doesn't move money."
    assert len(llm.log) == 2 and not body.get("missing")


async def test_tool_hidden_by_policy_is_named_in_the_answer(app):
    c, http = app
    gap = {"needs": [{"outcome": "shred a file permanently", "tool": "none"}], "goal": "destroy file", "nodes": []}
    body, _, _ = await run(c, http, "Shred my old tax return", gap, dict(gap), deny=["files__shred*"])
    assert body["status"] == "out_of_scope", body
    assert "files__shred" in body["missing"][0]["blocked"]
    assert "your rules turn off files__shred" in body["reply"]


async def test_unrelated_nearest_tool_never_binds_silently(app):
    c, http = app
    plan = {"needs": [], "goal": "groceries", "nodes": [{"id": "n1", "type": "tool", "capability": "order groceries online",
                                            "args": {"items": ["milk"]}}]}
    body, _, llm = await run(c, http, "Order milk and eggs online", plan, dict(plan))
    assert body["status"] == "out_of_scope", body
    assert body["missing"][0]["need"] == "order groceries online"
    assert len(llm.log) == 2 and body.get("tool_calls") is None

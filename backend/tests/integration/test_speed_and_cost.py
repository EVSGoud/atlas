"""Speed and cost: each person's settings (tools per request, when tool descriptions are written, model tokens per
request), and adding a server with a slow or rate-limited model: its tools work at once, and nothing is locked while
the model writes."""
import asyncio
import time

import pytest

from atlas.infra.llm.base import LLMError, ScriptedLLM
from tests.conftest import signup
from tests.integration.test_mcp_onboarding import notes_url  # noqa: F401  (a fixture)

pytest.importorskip("mcp.server.mcpserver")

BETTER = {"description": "Find notes by words in them.", "example_queries": ["notes about rent"],
          "capabilities": ["find notes"]}


class SlowLLM(ScriptedLLM):
    """A model that takes `delay` seconds for each tool description, like a free tier waiting out its rate limit."""

    def __init__(self, delay: float) -> None:
        super().__init__({"enrich": lambda system, user: dict(BETTER)})
        self.delay = delay

    async def json(self, **kw):  # type: ignore[no-untyped-def,override]
        if kw.get("purpose") == "enrich":
            await asyncio.sleep(self.delay)
        return await super().json(**kw)


class LimitedLLM(ScriptedLLM):
    """A model still rate-limiting after its own retries."""

    def __init__(self) -> None:
        super().__init__({})

    async def json(self, **kw):  # type: ignore[no-untyped-def,override]
        self.calls += 1
        raise LLMError("429 Too Many Requests", status=429)


async def prefs(client, me, **body):  # type: ignore[no-untyped-def]
    r = await client.put("/v1/preferences", json=body, headers=me["headers"])
    return r


async def tools_of(client, me, app="notes"):  # type: ignore[no-untyped-def]
    return {t["name"]: t for t in (await client.get("/v1/tools", headers=me["headers"])).json() if t["app"] == app}


# ---------------------------------------------------------------- the settings
async def test_defaults_are_the_servers_and_each_person_has_their_own(client, container):
    me, other = await signup(client, "p1@x.io"), await signup(client, "p2@x.io")
    got = (await client.get("/v1/preferences", headers=me["headers"])).json()
    assert got["tool_budget"] == container.settings.tool_budget and got["enrich"] == "background"
    assert got["max_tokens"] == container.settings.max_tokens_per_run and got["defaults"]["tool_budget"] == got["tool_budget"]
    r = await prefs(client, me, tool_budget=12, enrich="off", max_tokens=50_000)
    assert r.status_code == 200 and (r.json()["tool_budget"], r.json()["enrich"], r.json()["max_tokens"]) == (12, "off", 50_000)
    assert (await client.get("/v1/preferences", headers=me["headers"])).json()["tool_budget"] == 12     # kept
    assert (await client.get("/v1/preferences", headers=other["headers"])).json()["tool_budget"] == got["tool_budget"]
    r = await prefs(client, me, enrich="now")                                   # one change leaves the rest
    assert (r.json()["tool_budget"], r.json()["enrich"]) == (12, "now")


@pytest.mark.parametrize("body, problem", [({"tool_budget": 3}, "from 8 to 40"), ({"tool_budget": 99}, "from 8 to 40"),
                                           ({"enrich": "sometimes"}, "one of off, background, now"),
                                           ({"max_tokens": 10}, "from 20,000"), ({"tool_budget": True}, "whole number")])
async def test_a_setting_out_of_range_is_refused(client, body, problem):
    me = await signup(client, f"bad{time.monotonic_ns()}@x.io")
    r = await prefs(client, me, **body)
    assert r.status_code == 400 and problem in r.text


async def test_fewer_tools_per_request_means_a_smaller_menu(client, container):
    me = await signup(client, "menu@x.io")
    await prefs(client, me, tool_budget=8)
    container.models.llm_override = lambda uid: ScriptedLLM(
        {"plan": {"needs": [], "goal": "g", "nodes": [], "out_of_scope": "nothing fits"}})
    run = (await client.post("/v1/chat?wait=true", json={"session_id": "m1", "message": "check my flight and email Sam"},
                             headers=me["headers"])).json()
    assert 0 < len(run["loaded_tools"]) <= 8, run["loaded_tools"]


# ---------------------------------------------------------------- adding a server with a slow model
async def test_in_the_background_the_tools_work_at_once_and_get_better_words_later(client, container, notes_url):  # noqa: F811
    me = await signup(client, "bg@x.io")
    llm = SlowLLM(delay=0.6)
    container.models.llm_override = lambda uid: llm
    t0 = time.monotonic()
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "notes", "url": notes_url},
                               headers=me["headers"])).json()
    assert added["status"] == "ready" and time.monotonic() - t0 < 0.6, added       # didn't wait for the model
    assert sorted(added["report"]["enrich_later"]) == ["notes__get_note", "notes__search_notes"]
    before = await tools_of(client, me)
    assert before["notes__search_notes"]["description"] == "Search the user's personal notes by keyword."
    await container.queue.drain()                                                   # the descriptions, later
    after = await tools_of(client, me)
    assert after["notes__search_notes"]["description"].startswith("Find notes by words in them.")
    assert llm.calls == 2
    again = await client.post(f"/v1/tools/servers/{added['id']}/refresh?wait=true", headers=me["headers"])
    await container.queue.drain()
    assert again.status_code == 202 and llm.calls == 2                              # described once: no more calls


async def test_right_away_waits_for_the_model_but_locks_no_one_out(client, container, notes_url):  # noqa: F811
    """The bug a slow model showed: the database stayed locked while the model wrote, so other writes failed."""
    me = await signup(client, "now@x.io")
    await prefs(client, me, enrich="now")
    container.models.llm_override = lambda uid: SlowLLM(delay=0.8)
    adding = asyncio.create_task(client.post("/v1/tools/servers?wait=true", json={"app": "notes", "url": notes_url},
                                             headers=me["headers"]))
    await asyncio.sleep(1.2)                       # the model is on the second tool: the first is described
    t0 = time.monotonic()
    other = await signup(client, "meanwhile@x.io")                              # writes: an account, a session
    r = await prefs(client, other, tool_budget=10)                               # and a setting
    assert r.status_code == 200 and time.monotonic() - t0 < 0.5                  # not waiting behind the model
    added = (await adding).json()
    assert added["status"] == "ready" and added["report"]["enriched"] == 2


async def test_a_rate_limited_model_stops_asking_and_the_tools_still_work(client, container, notes_url):  # noqa: F811
    me = await signup(client, "limited@x.io")
    llm = LimitedLLM()
    container.models.llm_override = lambda uid: llm
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "notes", "url": notes_url},
                               headers=me["headers"])).json()
    await container.queue.drain()
    assert added["status"] == "ready" and llm.calls == 1                        # asked once, then stopped
    assert set(await tools_of(client, me)) == {"notes__get_note", "notes__search_notes"}


async def test_off_makes_no_model_calls(client, container, notes_url):  # noqa: F811
    me = await signup(client, "off@x.io")
    await prefs(client, me, enrich="off")
    llm = SlowLLM(delay=0)
    container.models.llm_override = lambda uid: llm
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "notes", "url": notes_url},
                               headers=me["headers"])).json()
    await container.queue.drain()
    assert added["status"] == "ready" and added["report"]["enrich_later"] == [] and llm.calls == 0

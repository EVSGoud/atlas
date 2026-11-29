"""The planner's fix-up turn and the timings a run keeps. Real container, scripted model."""
from atlas.infra.llm.base import ScriptedLLM
from examples.flight_delay.world import FLIGHT_REQUEST, seed_user
from tests.conftest import signup

UNNAMED = {"needs": [], "goal": "g", "nodes": [{"id": "n1", "type": "tool", "args": {}}]}
NAMED = {"needs": [], "goal": "g", "nodes": [{"id": "n1", "type": "tool", "capability": "list calendar events", "args": {}}]}


async def test_a_tool_step_without_a_capability_is_sent_back_to_the_planner(client, container):
    me = await signup(client, "f@x.io")
    await seed_user(container, me["user_id"])
    llm = ScriptedLLM({"plan": [UNNAMED, NAMED], "answer": {"reply": "done"}})
    container.models.llm_override = lambda uid: llm
    out = (await client.post("/v1/chat?wait=true", json={"session_id": "s1", "message": "my events"},
                             headers=me["headers"])).json()
    assert out["status"] == "done", out
    plans = [e for e in llm.log if e["purpose"] == "plan"]
    assert len(plans) == 2
    assert "n1: a 'tool' step needs 'capability' set to one of the names in the menu" in plans[1]["user"]


async def test_an_outcome_called_impossible_that_a_step_does_word_for_word_is_not_a_gap(client, container):
    me = await signup(client, "c@x.io")
    await seed_user(container, me["user_id"])
    both = {**NAMED, "needs": [{"outcome": "list calendar events", "tool": "none"}]}
    llm = ScriptedLLM({"plan": both, "answer": {"reply": "done"}})
    container.models.llm_override = lambda uid: llm
    out = (await client.post("/v1/chat?wait=true", json={"session_id": "s1", "message": "my events"},
                             headers=me["headers"])).json()
    assert out["status"] == "done", out
    assert [e["purpose"] for e in llm.log].count("plan") == 1          # no expansion turn, no refusal


async def test_a_request_only_partly_in_scope_asks_before_doing_the_rest(client, container):
    me = await signup(client, "p@x.io")
    await seed_user(container, me["user_id"])
    half = {**NAMED, "needs": [{"outcome": "my events", "tool": "list calendar events"},
                               {"outcome": "book a taxi", "tool": "none"}]}
    llm = ScriptedLLM({"plan": [half, half], "answer": {"reply": "Here are your events; I can't book taxis yet."}})
    container.models.llm_override = lambda uid: llm
    out = (await client.post("/v1/chat?wait=true", json={"session_id": "s1", "message": "list my events and book a taxi"},
                             headers=me["headers"])).json()
    assert out["status"] == "waiting" and out["pending"]["kind"] == "approval", out
    msg = out["pending"]["message"]
    assert "I can't do this part yet" in msg and "book a taxi" in msg and "list calendar events" in msg
    assert out["unsupported"] == [{"need": "book a taxi", "why": ""}]
    assert out.get("tool_calls", 0) == 0                                    # nothing ran before the yes
    done = (await client.post(f"/v1/runs/{out['run_id']}/approve?wait=true", json={}, headers=me["headers"])).json()
    assert done["status"] == "partial", done                               # the taxi really wasn't booked
    assert "Not done, no tool can do this yet: book a taxi" in done["notes"]


async def test_bad_arguments_are_sent_back_before_anything_runs(client, container):
    me = await signup(client, "b@x.io")
    await seed_user(container, me["user_id"])
    bad = {"needs": [], "goal": "g", "nodes": [{"id": "n1", "type": "tool", "capability": "flight status", "args": {}}]}
    llm = ScriptedLLM({"plan": [bad, bad, bad]})
    container.models.llm_override = lambda uid: llm
    out = (await client.post("/v1/chat?wait=true", json={"session_id": "s1", "message": "my flight"},
                             headers=me["headers"])).json()
    assert out["status"] == "failed" and out["errors"] == ["n1: flights__get_status needs the argument 'flight'"]
    assert "flights__get_status needs the argument 'flight'" in llm.log[1]["user"]      # the fix-up turn saw it


async def test_a_run_keeps_where_its_time_went(client, container):
    me = await signup(client, "t@x.io")
    await seed_user(container, me["user_id"])
    out = (await client.post("/v1/chat?wait=true", json={"session_id": "s1", "message": FLIGHT_REQUEST},
                             headers=me["headers"])).json()
    t = out["timings"]
    assert t["search_ms"] >= 0 and t["planning_ms"] >= 0
    assert t["tools"] and all(set(x) == {"tool", "ms"} for x in t["tools"])

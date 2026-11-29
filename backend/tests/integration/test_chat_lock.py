"""One request at a time per chat: a second message waits until the first is finished or stopped. Other chats are free,
and a request waiting on you (a question, an approval, a sign-in) can always be stopped."""
import httpx
import pytest

from atlas.infra.llm.base import ScriptedLLM
from tests.conftest import signup

LOOKUP = {"app": "crm", "name": "get_customer", "description": "Read a customer's record by name.", "method": "GET",
          "endpoint": "https://crm.example.com/customers", "capabilities": ["look up customer"],
          "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}
PLAN = {"needs": [], "goal": "Look up the customer", "nodes": [
    {"id": "n1", "type": "tool", "capability": "look up customer", "args": {"name": "Ada"}}]}


@pytest.fixture
async def asks(client, container):
    """A chat whose request stops to ask which Ada."""
    me = await signup(client, "lock@x.io")
    assert (await client.post("/v1/tools", json=LOOKUP, headers=me["headers"])).status_code == 201
    container.http_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404, json={})))
    container.models.llm_override = lambda uid: ScriptedLLM({
        "plan": PLAN, "repair": {"action": "ask_user", "reason": "x", "question": "Which Ada?"},
        "answer": {"reply": "ok"}})

    async def say(text: str, session: str = "c1") -> httpx.Response:
        return await client.post("/v1/chat?wait=true", json={"session_id": session, "message": text}, headers=me["headers"])
    return me, say


async def test_a_chat_takes_one_request_at_a_time(asks):
    _, say = asks
    first = (await say("look up Ada")).json()
    assert first["status"] == "waiting"
    again = await say("and Bob too")
    assert again.status_code == 409 and "still working" in again.text
    assert (await say("look up Ada", session="c2")).status_code == 200          # another chat is free


async def test_stopping_a_waiting_request_frees_the_chat(asks, client):
    me, say = asks
    run = (await say("look up Ada")).json()
    stopped = (await client.post(f"/v1/runs/{run['run_id']}/stop?wait=true", headers=me["headers"])).json()
    assert stopped["status"] == "cancelled"
    assert (await say("look up Ada")).status_code == 200
    late = await client.post(f"/v1/runs/{run['run_id']}/stop?wait=true", headers=me["headers"])
    assert late.status_code == 409                                              # only a waiting request can be stopped

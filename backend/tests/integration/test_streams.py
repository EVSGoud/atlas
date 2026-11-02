"""Live updates (server-sent events): a run's stream sends its state and ends once the run settles; a
change notified in this process wakes a waiting stream at once."""
import asyncio
import json

from atlas.api import streams
from atlas.core.changes import Changes
from tests.conftest import signup
from tests.integration.test_laptop_and_resume import boot, laptop_settings  # noqa: F401  (fixture)
from tests.integration.test_library_api import app  # noqa: F401  (fixture: the desktop app with the library)


def events(body: str) -> list[dict]:
    return [json.loads(line[5:]) for line in body.split("\n") if line.startswith("data:")]


async def test_run_stream_sends_the_run_and_ends_when_it_waits_for_approval(laptop_settings):  # noqa: F811
    c, http = await boot(laptop_settings)
    try:
        me = await signup(http, "me@x.io")
        run = (await http.post("/v1/chat?wait=true", json={"session_id": "s1", "message": "tidy my files"},
                               headers=me["headers"])).json()
        r = await http.get(f"/v1/runs/{run['run_id']}/events", headers=me["headers"])
        assert r.headers["content-type"].startswith("text/event-stream")
        sent = events(r.text)
        assert len(sent) == 1 and sent[0]["run"]["pending"]["kind"] == "approval"
        assert any(e["event"] == "paused" for e in sent[0]["trace"])
        assert (await http.get("/v1/runs/nope/events", headers=me["headers"])).status_code == 404
        other = await signup(http, "other@x.io")
        assert (await http.get(f"/v1/runs/{run['run_id']}/events", headers=other["headers"])).status_code == 404
    finally:
        await http.aclose()
        await c.shutdown()


async def test_library_stream_ends_after_its_time(app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(streams, "STREAM_S", 1.5)
    c, http = app
    sent = events((await http.get("/v1/library/events")).text)
    assert len(sent) == 1 and sent[0]["job"]["state"] == "idle"          # nothing changed: one event


async def test_a_notified_change_wakes_the_waiter_at_once():
    ch = Changes()
    waiter = asyncio.create_task(ch.wait("run1", 5.0))
    await asyncio.sleep(0.01)
    ch.notify("run2")
    ch.notify("run1")
    assert await asyncio.wait_for(waiter, 1.0) is True
    assert await ch.wait("run1", 0.01) is False and ch._waiting == {}

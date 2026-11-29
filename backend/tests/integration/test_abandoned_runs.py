"""Runs nobody is working on any more: a worker died, or the user never came back. Real database, real sweep."""
import time

import pytest
import sqlalchemy as sa

from atlas.domain.models import Principal
from atlas.infra.db import models as m
from atlas.infra.db.repositories import RunRepo, RunSweep
from atlas.infra.llm.base import ScriptedLLM
from atlas.services.assistant import ABANDONED_S, MAX_RECOVERIES
from examples.flight_delay.world import FLIGHT_REQUEST, seed_user
from tests.conftest import signup


async def age(container, run_id, seconds, **values):
    async with container.db.session() as s:
        await s.execute(sa.update(m.RunRow).where(m.RunRow.id == run_id).values(updated_at=time.time() - seconds, **values))


async def row_of(container, run_id):
    async with container.db.session() as s:
        return await s.get(m.RunRow, run_id)


async def sweep(container):
    await container.assistant.sweep()
    await container.queue.drain()


async def lost_run(client, container, status):
    me = await signup(client, "q@x.io")
    await seed_user(container, me["user_id"])
    async with container.db.session() as s:
        await RunRepo(s, me["user_id"]).create("lost1", "s1", FLIGHT_REQUEST, {"principal": {"user_id": me["user_id"]}})
    await age(container, "lost1", ABANDONED_S + 1, status=status)


@pytest.fixture
async def paused(client, container):
    me = await signup(client, "me@x.io")
    await seed_user(container, me["user_id"])
    r = (await client.post("/v1/chat?wait=true", json={"session_id": "s1", "message": FLIGHT_REQUEST},
                           headers=me["headers"])).json()
    assert r["status"] == "waiting" and r["pending"]["kind"] == "approval", r
    return me, r


@pytest.mark.parametrize("status", ["queued", "planning"])
async def test_a_run_lost_before_any_work_is_planned_again(client, container, status):
    await lost_run(client, container, status)
    await sweep(container)
    row = await row_of(container, "lost1")
    assert row.status == "waiting" and row.snapshot["recoveries"] == 1


async def test_an_approval_that_never_took_effect_goes_back_to_waiting(paused, container):
    _, body = paused
    await age(container, body["run_id"], ABANDONED_S + 1, status="running")     # claimed, then the job was lost
    await sweep(container)
    row = await row_of(container, body["run_id"])
    assert row.status == "waiting" and row.snapshot["pending"]["kind"] == "approval"


async def test_a_run_cut_off_mid_way_continues_from_its_last_save(paused, container):
    me, body = paused
    run_id = body["run_id"]
    snap = dict((await row_of(container, run_id)).snapshot)
    snap.update(pending=None, status="running", state={**snap["state"], snap["pending"]["node"]: "done"})
    async with container.db.session() as s:
        await RunRepo(s, me["user_id"]).save(run_id, "running", snap)
    await age(container, run_id, ABANDONED_S + 1)
    await sweep(container)
    row = await row_of(container, run_id)
    assert row.snapshot["recoveries"] == 1 and row.status in ("waiting", "done")
    assert any(e["event"] == "recovered" for e in row.snapshot["trace"])


async def test_a_run_that_keeps_crashing_stops_being_retried(paused, container):
    me, body = paused
    run_id = body["run_id"]
    snap = {**(await row_of(container, run_id)).snapshot, "pending": None, "recoveries": MAX_RECOVERIES}
    async with container.db.session() as s:
        await RunRepo(s, me["user_id"]).save(run_id, "running", snap)
    await age(container, run_id, ABANDONED_S + 1)
    await sweep(container)
    assert (await row_of(container, run_id)).status == "failed"


async def test_a_heartbeat_keeps_a_slow_run_from_being_taken(paused, container):
    _, body = paused
    await age(container, body["run_id"], ABANDONED_S + 1, status="running")
    async with container.db.session() as s:
        await RunSweep(s).touch(body["run_id"])
    await sweep(container)
    assert (await row_of(container, body["run_id"])).status == "running"


async def test_only_one_sweep_gets_an_abandoned_run(paused, container):
    _, body = paused
    await age(container, body["run_id"], ABANDONED_S + 1, status="running")
    row = await row_of(container, body["run_id"])
    async with container.db.session() as s:
        assert await RunSweep(s).take(row) is True
    async with container.db.session() as s:
        assert await RunSweep(s).take(row) is False


async def test_a_second_start_job_does_nothing(paused, container):
    me, body = paused
    before = (await row_of(container, body["run_id"])).snapshot
    await container.assistant.handle_job({"type": "start", "run_id": body["run_id"],
                                          "principal": Principal(user_id=me["user_id"]).model_dump()})
    assert (await row_of(container, body["run_id"])).snapshot == before


async def test_a_redelivered_job_is_left_to_the_sweep():
    pytest.importorskip("arq")
    from atlas.workers.arq_worker import process_job

    class Refuses:
        async def handle_job(self, job):
            raise AssertionError("must not run again")

    await process_job({"c": Refuses(), "job_try": 2}, {"type": "start", "run_id": "r1"})


async def test_a_paused_run_expires_and_can_still_be_undone(paused, container, client):
    me, body = paused
    run_id = body["run_id"]
    await sweep(container)
    assert (await row_of(container, run_id)).status == "waiting"       # not yet
    await age(container, run_id, container.settings.approval_ttl_s + 1)
    await sweep(container)
    out = (await client.get(f"/v1/runs/{run_id}", headers=me["headers"])).json()
    assert out["status"] == "expired" and "waited too long" in out["reply"] and "pending" not in out
    assert (await client.post(f"/v1/runs/{run_id}/approve", json={}, headers=me["headers"])).status_code == 409
    undo = (await client.post(f"/v1/runs/{run_id}/undo?wait=true", headers=me["headers"])).json()
    assert undo["undo_report"]


async def test_the_view_says_when_a_pause_runs_out(paused):
    assert paused[1]["pending"]["expires_at"] > time.time()


async def test_the_planner_sees_arguments(container, client):
    me = await signup(client, "m@x.io")
    await seed_user(container, me["user_id"])
    llm = ScriptedLLM({"plan": {"needs": [], "goal": "g", "nodes": [], "out_of_scope": "nope"}})
    container.models.llm_override = lambda uid: llm
    await client.post("/v1/chat?wait=true", json={"session_id": "s2", "message": "find my events"}, headers=me["headers"])
    menu = llm.log[0]["user"]
    assert "- list calendar events\n    what: List calendar events in a time range." in menu
    assert 'args: date (string; default "today")' in menu and "returns: events" in menu

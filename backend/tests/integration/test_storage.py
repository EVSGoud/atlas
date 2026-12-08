"""Storage: Atlas measures its data folder, cleans up what's past its keep-for date, and pauses new work (and file
indexing) when the limit is reached, without removing anything a person made to make room."""
import time

from sqlalchemy import select, update

from atlas.infra.db import models as m
from atlas.infra.db.repositories import AuditTrail, MetaRepo, ResultRepo, RunRepo, SessionRepo
from atlas.services.storage import DAY, MB
from tests.conftest import signup

BIG = {"rows": ["x" * 200] * 50}


async def _run(c, uid, run_id, chat, status, *, age_days=0.0, result=True):
    """A run in a chat, last changed `age_days` ago, with a stored tool result."""
    when = time.time() - age_days * DAY
    async with c.db.session() as s:
        await SessionRepo(s, uid).opened(chat, "hello")
        await RunRepo(s, uid).create(run_id, chat, "do it", {"principal": {"user_id": uid}})
        await RunRepo(s, uid).save(run_id, status, {"principal": {"user_id": uid}, "reply": "Done.",
                                                    "trace": [{"event": "x"}] * 20, "journal": [{"tool": "t"}],
                                                    "outputs": {"n1": BIG}})
        if result:
            await ResultRepo(s).put(run_id, "n1", BIG, "d1")
        await s.execute(update(m.RunRow).where(m.RunRow.id == run_id).values(updated_at=when))
        await s.execute(update(m.SessionRow).where(m.SessionRow.id == chat).values(updated_at=when))
        await s.commit()


async def _row(c, run_id):
    async with c.db.session() as s:
        return (await s.execute(select(m.RunRow).where(m.RunRow.id == run_id))).scalar_one_or_none()


async def _results(c, run_id):
    async with c.db.session() as s:
        return (await s.execute(select(m.RunResult).where(m.RunResult.run_id == run_id))).scalars().all()


async def test_settings_have_defaults_ranges_and_only_the_owner_changes_them(client):
    owner = await signup(client, "owner@x.io")             # the first account is the admin
    other = await signup(client, "other@x.io")
    v = (await client.get("/v1/storage", headers=owner["headers"])).json()
    assert v["settings"] == v["defaults"] == {"limit_mb": 2048, "min_free_mb": 1024, "details_days": 30,
                                              "chats_days": 0, "audit_days": 365, "log_mb": 5}
    assert v["usage"]["state"] in ("ok", "warn", "full") and v["usage"]["files"]["database"] > 0
    r = await client.put("/v1/storage", json={"limit_mb": 10}, headers=owner["headers"])
    assert r.status_code == 400 and "limit_mb" in r.json()["error"]["message"]
    assert (await client.put("/v1/storage", json={"limit_mb": 4096}, headers=other["headers"])).status_code == 403
    v = (await client.put("/v1/storage", json={"limit_mb": 4096, "chats_days": 90}, headers=owner["headers"])).json()
    assert v["settings"]["limit_mb"] == 4096 and v["settings"]["chats_days"] == 90 and v["settings"]["audit_days"] == 365


async def test_old_finished_runs_keep_their_chat_and_lose_their_details(container, client):
    me = await signup(client, "a@x.io")
    uid = me["user_id"]
    await _run(container, uid, "old", "chat1", "done", age_days=40)
    await _run(container, uid, "new", "chat1", "done", age_days=1)
    await _run(container, uid, "paused", "chat2", "waiting", age_days=40)       # waiting for you: never touched
    out = await container.storage.tidy()
    assert out["cleaned"]["runs_slimmed"] == 1
    old = (await _row(container, "old")).snapshot
    assert old["reply"] == "Done." and old["slim"] and "trace" not in old and "journal" not in old
    assert not await _results(container, "old")
    assert await _results(container, "new") and "trace" in (await _row(container, "new")).snapshot
    assert await _results(container, "paused") and "trace" in (await _row(container, "paused")).snapshot
    view = (await client.get("/v1/runs/old", headers=me["headers"])).json()
    assert view["reply"] == "Done." and not view["can_undo"]                    # still in its chat; undo is gone
    assert (await container.storage.tidy())["cleaned"]["runs_slimmed"] == 0      # once is enough


async def test_old_chats_go_only_when_asked_and_never_while_busy(container, client):
    me = await signup(client, "b@x.io")
    uid = me["user_id"]
    await _run(container, uid, "r1", "quiet", "done", age_days=100)
    await _run(container, uid, "r2", "busy", "waiting", age_days=100)
    assert (await container.storage.tidy())["cleaned"]["chats_removed"] == 0     # default: chats are kept forever
    async with container.db.session() as s:
        await container.storage.put(s, {"chats_days": 30})
    assert (await container.storage.tidy())["cleaned"]["chats_removed"] == 1
    async with container.db.session() as s:
        assert await SessionRepo(s, uid).get("quiet") is None
        assert await SessionRepo(s, uid).get("busy") is not None
        events = [e.event for e in await AuditTrail(s, uid).list()]
    assert "conversation_expired" in events                                     # the record says why it went
    assert await _row(container, "r1") is None and await _row(container, "r2") is not None


async def test_the_audit_log_and_mcp_logs_are_kept_small(container, client):
    me = await signup(client, "c@x.io")
    async with container.db.session() as s:
        await AuditTrail(s, me["user_id"]).add(None, None, [{"event": "old"}, {"event": "new"}])
        old = (await s.execute(select(m.AuditEvent).where(m.AuditEvent.event == "old"))).scalar_one()
        old.created_at = time.time() - 400 * DAY
        await s.commit()
    logs = container.settings.data_dir / "logs" / "mcp"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "srv.log").write_bytes(b"".join(b"line %d\n" % i for i in range(1_000_000)))   # about 12 MB
    out = (await container.storage.tidy())["cleaned"]
    assert out["audit_removed"] == 1 and out["log_bytes_cut"] > 0
    text = (logs / "srv.log").read_bytes()
    assert len(text) <= 5 * MB + 100 and text.endswith(b"line 999999\n")
    assert text.startswith(b"[earlier lines removed") and text.split(b"\n")[1].startswith(b"line ")   # whole lines


class FakeRunner:
    def __init__(self) -> None:
        self.paused = False

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False


async def test_full_pauses_new_requests_and_indexing_until_there_is_room(container, client):
    me = await signup(client, "d@x.io")
    lib = type("Lib", (), {"unavailable": None, "runner": FakeRunner()})()
    container.storage.library = lib
    async with container.db.session() as s:
        await container.storage.put(s, {"limit_mb": 256})
    (container.settings.data_dir / "filler.bin").write_bytes(b"\0" * (257 * MB))       # over the limit
    out = await container.storage.tidy()
    assert out["state"] == "full" and lib.runner.paused
    r = await client.post("/v1/chat", json={"session_id": "s1", "message": "hello"}, headers=me["headers"])
    assert r.status_code == 507 and r.json()["error"]["code"] == "storage_full"
    assert "256 MB limit" in r.json()["error"]["message"] and "Settings" in r.json()["error"]["message"]
    assert (container.settings.data_dir / "filler.bin").exists()                         # not ours to remove

    (container.settings.data_dir / "filler.bin").unlink()
    out = await container.storage.tidy()
    assert out["state"] != "full" and not lib.runner.paused                               # back on by itself
    assert (await client.post("/v1/chat", json={"session_id": "s1", "message": "hello"},
                              headers=me["headers"])).status_code != 507


async def test_indexing_the_person_paused_stays_paused(container):
    lib = type("Lib", (), {"unavailable": None, "runner": FakeRunner()})()
    lib.runner.paused = True                                                              # paused by the person
    container.storage.library = lib
    async with container.db.session() as s:
        await container.storage.put(s, {"limit_mb": 256})
    (container.settings.data_dir / "filler.bin").write_bytes(b"\0" * (257 * MB))
    await container.storage.tidy()
    (container.settings.data_dir / "filler.bin").unlink()
    await container.storage.tidy()
    assert lib.runner.paused                                                              # not storage's to resume
    async with container.db.session() as s:
        assert await MetaRepo(s).get("storage:paused_library") != "1"


async def test_near_the_limit_every_finished_runs_details_go_first(container, client):
    me = await signup(client, "e@x.io")
    await _run(container, me["user_id"], "fresh", "c1", "done", age_days=0)
    async with container.db.session() as s:
        await container.storage.put(s, {"limit_mb": 256})
    (container.settings.data_dir / "filler.bin").write_bytes(b"\0" * (235 * MB))       # about 92% of the limit
    out = await container.storage.tidy()
    assert out["cleaned"]["runs_slimmed"] == 1 and (await _row(container, "fresh")).snapshot["slim"]
    assert out["state"] == "warn"

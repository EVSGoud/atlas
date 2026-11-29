"""Large results are stored once, by reference, and come back whole; grants keep their destination across saves."""
import sqlalchemy as sa

from atlas.domain.policy import PolicyEngine
from atlas.infra.db import models as m
from atlas.infra.db.repositories import PolicyRepo, RunRepo, ToolRepo
from atlas.services.assistant import STORED_ABOVE, _loaded, _stored
from tests.conftest import signup

BIG = {"text": "x" * (STORED_ABOVE + 10)}


async def test_a_large_result_is_stored_once_and_comes_back_whole(client, container):
    me = await signup(client, "r@x.io")
    async with container.db.session() as s:
        await RunRepo(s, me["user_id"]).create("run1", "s1", "read it", {})
        snap = {"outputs": {"n1": BIG, "n2": {"small": 1}}, "partial": {}}
        saved = await _stored(s, "run1", snap)
        assert saved["outputs"]["n1"] == {"$stored": "outputs.n1"} and saved["outputs"]["n2"] == {"small": 1}
        assert snap["outputs"]["n1"] == BIG                              # the live run's data is untouched
        await RunRepo(s, me["user_id"]).save("run1", "running", saved)
    async with container.db.session() as s:
        row = await s.get(m.RunRow, "run1")
        assert (await _loaded(s, "run1", row.snapshot))["outputs"]["n1"] == BIG
        await _stored(s, "run1", snap)                                   # the same result again: not rewritten
        assert (await s.execute(sa.select(sa.func.count()).select_from(m.RunResult))).scalar() == 1


async def test_deleting_a_chat_takes_its_stored_results_with_it(client, container):
    me = await signup(client, "d@x.io")
    async with container.db.session() as s:
        await RunRepo(s, me["user_id"]).create("run2", "c9", "read it", {})
        await RunRepo(s, me["user_id"]).save("run2", "done", await _stored(s, "run2", {"outputs": {"n1": BIG}}))
    assert (await client.delete("/v1/conversations/c9", headers=me["headers"])).status_code == 204
    async with container.db.session() as s:
        assert (await s.execute(sa.select(sa.func.count()).select_from(m.RunResult))).scalar() == 0


async def test_a_grant_keeps_its_destination_across_saves_and_goes_when_the_tool_changes(client, container):
    me = await signup(client, "g@x.io")
    engine = PolicyEngine()
    engine.grant(me["user_id"], "mail__send", "always", None, {"to": "sam@x.io"})
    async with container.db.session() as s:
        await container.policies.flush(s, me["user_id"], engine)
    async with container.db.session() as s:
        back = await container.policies.engine_for(s, me["user_id"])
    assert back.granted(me["user_id"], "mail__send", None, {"to": "sam@x.io"})
    assert not back.granted(me["user_id"], "mail__send", None, {"to": "evil@x.io"})
    async with container.db.session() as s:
        await ToolRepo(s).drop_grants(me["user_id"], "mail__send")
    async with container.db.session() as s:
        assert await PolicyRepo(s, me["user_id"]).grants() == []

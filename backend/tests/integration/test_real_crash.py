"""A real crash: a separate process is killed in the middle of a tool call, with nothing cleaned up. A new process
then finds the run on the same database and carries on from what was saved."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from atlas.container import Container
from atlas.core.config import Settings
from atlas.domain.models import Principal, Risk
from atlas.infra.db import models as m
from atlas.infra.llm.base import ScriptedLLM

PLAN = {"needs": [], "goal": "Look it up, then save it", "nodes": [
    {"id": "n1", "type": "tool", "capability": "look up the record"},
    {"id": "n2", "type": "tool", "capability": "save the record", "deps": ["n1"]},
]}
RUN_ID_FILE = "run_id.txt"
ME = Principal(user_id="owner-1", scopes=["chat", "runs"])


def register(container: Container) -> None:
    """The plugin: a read that leaves a mark, and a write that dies on the way in if told to."""
    calls = Path(os.environ["CRASH_DIR"]) / "calls.txt"

    def mark(what: str) -> None:
        with calls.open("a") as f:
            f.write(what + "\n")

    @container.natives.tool("crm", "lookup", "Look up the record", capabilities=["look up the record"])
    async def lookup() -> dict[str, str]:
        mark("lookup")
        return {"name": "Ada"}

    @container.natives.tool("crm", "save", "Save the record", risk=Risk.WRITE, capabilities=["save the record"])
    async def save() -> dict[str, bool]:
        mark("save")
        if os.environ.get("CRASH_NOW"):
            os._exit(9)                # no cleanup, no goodbye
        return {"saved": True}


def settings(tmp: Path) -> Settings:
    return Settings(mode="local", single_user=False, data_dir=tmp, database_url=f"sqlite+aiosqlite:///{tmp / 'atlas.db'}")


async def boot(tmp: Path) -> Container:
    c = Container(settings(tmp), plugins=["tests.integration.test_real_crash:register"], retry_delay=0.0)
    c.models.llm_override = lambda uid: ScriptedLLM({"plan": json.loads(json.dumps(PLAN))})
    await c.startup()
    return c


async def victim(tmp: Path) -> None:
    c = await boot(tmp)
    async with c.db.session() as s:
        s.add(m.User(id=ME.user_id, email="me@x.io", password_hash="x", role="admin", scopes=[]))
    run = await c.assistant.chat(ME, "s1", "save the record", wait=True)
    (tmp / RUN_ID_FILE).write_text(run["run_id"])         # never reached: the tool kills the process


async def test_a_killed_process_leaves_a_run_the_next_one_can_finish(tmp_path, monkeypatch):
    from atlas.cli import migrate
    migrate(f"sqlite+aiosqlite:///{tmp_path / 'atlas.db'}")
    env = {**os.environ, "CRASH_DIR": str(tmp_path), "CRASH_NOW": "1", "ATLAS_KEYCHAIN": "false"}
    code = ("import asyncio, pathlib; from tests.integration.test_real_crash import victim; "
            f"asyncio.run(victim(pathlib.Path({str(tmp_path)!r})))")
    done = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                   cwd=Path(__file__).parents[2], timeout=120)
    assert done.returncode == 9, done.stderr[-2000:]
    assert (tmp_path / "calls.txt").read_text().split() == ["lookup", "save"]

    monkeypatch.setenv("CRASH_DIR", str(tmp_path))
    monkeypatch.delenv("CRASH_NOW", raising=False)
    c = await boot(tmp_path)
    try:
        await c.assistant.sweep(abandoned_after=0)        # what a local server does when it starts
        await c.queue.drain()
        async with c.db.session() as s:
            row = (await s.execute(m.RunRow.__table__.select())).one()
        assert row.status == "waiting", row.snapshot
        pending = row.snapshot["pending"]
        assert pending["kind"] == "approval" and "already have happened" in pending["payload"]["message"]
        assert (tmp_path / "calls.txt").read_text().split() == ["lookup", "save"]    # nothing repeated by itself

        out = await c.assistant.command(ME, row.id, "approve", {}, wait=True)        # the user says run it
        assert out["status"] == "done", out
        assert (tmp_path / "calls.txt").read_text().split() == ["lookup", "save", "save"]
    finally:
        await c.shutdown()

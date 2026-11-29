"""Laptop tools through the whole stack, and human-in-the-loop resumption after a restart:
a run pauses for approval, the process goes away, a fresh one picks the run up from the DB."""
import httpx
import pytest

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.container import Container
from atlas.core.config import Settings
from atlas.infra.llm.base import ScriptedLLM
from tests.conftest import signup

PLAN = {"needs": [], "goal": "Tidy up: archive the report, then delete old.txt", "nodes": [
    {"id": "n1", "type": "tool", "capability": "create folder", "args": {"path": "Archive"}},
    {"id": "n2", "type": "tool", "capability": "move or rename file", "deps": ["n1"],
     "args": {"src": "report.txt", "dst": "Archive"}},
    {"id": "n3", "type": "approval", "deps": ["n2"], "show": ["${n2}"], "intent": "Also delete old.txt?"},
    {"id": "n4", "type": "tool", "capability": "delete file", "deps": ["n3"], "args": {"path": "old.txt"}},
]}


@pytest.fixture
def laptop_settings(db_url, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "report.txt").write_text("Q3 numbers")
    (home / "old.txt").write_text("stale")
    return Settings(mode="local", single_user=False, data_dir=tmp_path / "data", database_url=db_url, laptop_root=home)


async def boot(settings):
    c = Container(settings, plugins=["atlas.plugins.laptop"], retry_delay=0.0)
    c.models.llm_override = lambda uid: ScriptedLLM({"plan": PLAN})
    await c.startup()
    app = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    return c, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")


async def pause_then_restart(settings):
    c1, http1 = await boot(settings)
    me = await signup(http1, "me@x.io")
    r = (await http1.post("/v1/chat?wait=true", json={"session_id": "s1", "message": "tidy my files"},
                          headers=me["headers"])).json()
    assert r["status"] == "waiting" and r["pending"]["kind"] == "approval", r
    home = settings.laptop_root
    assert (home / "Archive" / "report.txt").exists() and (home / "old.txt").exists()
    await http1.aclose()
    await c1.shutdown()                                     # the process "goes away" mid-approval
    c2, http2 = await boot(settings)
    return c2, http2, me, r["run_id"]


async def test_cancel_after_restart_rolls_back_real_files(laptop_settings):
    c, http, me, run_id = await pause_then_restart(laptop_settings)
    out = (await http.post(f"/v1/runs/{run_id}/approve?wait=true", json={"cancel": True},
                           headers=me["headers"])).json()
    home = laptop_settings.laptop_root
    assert out["status"] == "cancelled", out
    assert (home / "report.txt").read_text() == "Q3 numbers"
    assert not (home / "Archive").exists() and (home / "old.txt").exists()
    await http.aclose()
    await c.shutdown()


async def test_approve_after_restart_then_undo_restores_the_deleted_file(laptop_settings):
    c, http, me, run_id = await pause_then_restart(laptop_settings)
    home = laptop_settings.laptop_root
    out = (await http.post(f"/v1/runs/{run_id}/approve?wait=true", json={}, headers=me["headers"])).json()
    assert out["status"] == "done", out
    assert not (home / "old.txt").exists()
    undo = (await http.post(f"/v1/runs/{run_id}/undo?wait=true", headers=me["headers"])).json()
    assert (home / "old.txt").read_text() == "stale", undo
    assert (home / "report.txt").exists() and not (home / "Archive").exists()
    await http.aclose()
    await c.shutdown()


def test_laptop_plugin_refuses_cloud_mode(db_url):
    s = Settings(mode="cloud", database_url=db_url, secret_key="k" * 32, encryption_key="e",
                 require_email_verification=False)
    with pytest.raises(RuntimeError, match="local mode"):
        from atlas.plugins.laptop import register
        register(type("C", (), {"settings": s})())

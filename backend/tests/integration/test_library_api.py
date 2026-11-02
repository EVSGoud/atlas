"""The Library screen's API and first-run setup, in desktop mode as the app runs them (no models are loaded:
folders are added without starting a scan)."""
import httpx
import pytest

import atlas.library.folders as folders
from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.container import Container
from atlas.core.config import Settings

WEB = {"X-Atlas-Client": "web"}


@pytest.fixture
async def app(db_url, tmp_path, monkeypatch):
    monkeypatch.setattr(folders, "BLOCKED_DIRS", folders.BLOCKED_DIRS - {"appdata"})   # pytest's tmp is in AppData
    c = Container(Settings(mode="local", data_dir=tmp_path / "data", database_url=db_url),
                  plugins=["atlas.plugins.library"])
    c.desktop.url = "http://127.0.0.1:8000/app/"
    c.desktop.new_launch_token()
    await c.startup()
    api = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://127.0.0.1:8000") as http:
        r = await http.post("/v1/auth/desktop/open", json={"launch_token": c.desktop._token}, headers=WEB)
        http.headers.update({"Authorization": f"Bearer {r.json()['access_token']}", **WEB})
        yield c, http
    await c.shutdown()


async def test_folders_estimates_and_preferences(app, tmp_path):
    c, http = app
    docs = tmp_path / "docs"
    (docs / "trips").mkdir(parents=True)
    for name in ("lease.pdf", "notes.md", "trips/beach.jpg", "trips/clip.mp4"):
        (docs / name).write_bytes(b"x" * 100)

    start = (await http.get("/v1/library")).json()
    assert start["available"] and start["folders"] == [] and start["job"]["state"] == "idle"
    browse = (await http.get("/v1/library/browse", params={"path": str(docs)})).json()
    assert browse["dirs"] == ["trips"] and browse["parent"] == str(tmp_path)

    est = (await http.post("/v1/library/estimate", json={"path": str(docs), "kinds": ["documents", "photos"]})).json()
    assert est["files"] == 3 and est["by_kind"]["photos"]["files"] == 1 and "video" not in est["by_kind"]

    added = await http.post("/v1/library/folders", json={"path": str(docs), "exclude": ["trips/*.mp4"], "scan": False})
    assert added.status_code == 201
    fid = added.json()["id"]
    again = await http.post("/v1/library/folders", json={"path": str(docs / "trips"), "scan": False})
    assert again.status_code == 400 and "already covered" in again.json()["error"]["message"]
    bad = await http.post("/v1/library/folders", json={"path": str(docs), "kinds": ["spreadsheets"], "scan": False})
    assert bad.status_code == 400

    patched = await http.patch(f"/v1/library/folders/{fid}", json={"kinds": ["documents"], "max_files": 10, "scan": False})
    assert patched.json()["kinds"] == ["documents"] and patched.json()["max_files"] == 10
    prefs = (await http.put("/v1/library/preferences", json={"mode": "fast", "only_on_power": True})).json()
    assert prefs["mode"] == "fast" and prefs["only_on_power"] is True
    assert (await http.put("/v1/library/preferences", json={"mode": "turbo"})).status_code == 422

    saved = folders.FolderStore(tmp_path / "data" / "library.json")           # survives a restart
    assert saved.folders[0].kinds == ["documents"] and saved.prefs.only_on_power

    assert (await http.post("/v1/library/pause")).json()["state"] == "paused"
    assert (await http.post("/v1/library/resume")).json()["state"] == "idle"
    assert (await http.post("/v1/library/explode")).status_code == 404
    assert (await http.delete(f"/v1/library/folders/{fid}")).status_code == 204
    assert (await http.get("/v1/library")).json()["folders"] == []


async def test_setup_status(app):
    c, http = app
    s = (await http.get("/v1/setup")).json()
    assert s == {"completed": False, "model": {"ready": False, "own": False, "platform_default": False},
                 "library": {"enabled": True, "available": True, "reason": "", "folders": 0}, "single_user": True}
    assert (await http.post("/v1/setup/complete")).json() == {"completed": True}
    assert (await http.get("/v1/setup")).json()["completed"] is True


async def test_library_needs_the_plugin(client):
    from tests.conftest import signup
    me = await signup(client, "lib@x.io")
    r = await client.get("/v1/library", headers=me["headers"])
    assert r.status_code in (403, 404)

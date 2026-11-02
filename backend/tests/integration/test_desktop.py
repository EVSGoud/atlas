"""Single-user (desktop) mode: no accounts, a one-time launch token opens the app, an optional passphrase
locks it, and the local server refuses requests that don't come from this computer's own pages."""
import json
import stat
import sys

import httpx
import pytest

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.container import Container
from atlas.core.config import Settings
from atlas.infra.db.repositories import UserRepo

WEB = {"X-Atlas-Client": "web"}
PASSPHRASE = "correct horse battery"


@pytest.fixture
async def desk(db_url, tmp_path):
    c = Container(Settings(mode="local", data_dir=tmp_path, database_url=db_url))
    c.desktop.url = "http://127.0.0.1:8000/app/"
    c.desktop.new_launch_token()
    await c.startup()
    app = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000") as http:
        yield c, http
    await c.shutdown()


async def _open(c, http, **body):
    return await http.post("/v1/auth/desktop/open", json=body, headers=WEB)


async def test_no_accounts_and_launch_token_opens_once(desk, tmp_path):
    c, http = desk
    assert c.settings.single_user and (await http.get("/v1/auth/desktop")).json()["app_lock"] is False
    for path in ("/v1/auth/register", "/v1/auth/login", "/v1/auth/password/forgot"):
        r = await http.post(path, json={"email": "a@b.io", "password": "x" * 12})
        assert r.status_code == 404 and r.json()["error"]["code"] == "single_user", path

    assert (await _open(c, http, launch_token="guess")).json()["error"]["code"] == "launch_required"
    launch = json.loads((tmp_path / "launch.json").read_text())
    assert launch["url"] == "http://127.0.0.1:8000/app/" and launch["token"]
    if sys.platform != "win32":
        assert stat.S_IMODE((tmp_path / "launch.json").stat().st_mode) == 0o600
    r = await _open(c, http, launch_token=launch["token"])
    assert r.status_code == 200 and "httponly" in r.headers["set-cookie"].lower()
    me = (await http.get("/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})).json()
    assert me["role"] == "admin" and me["single_user"] is True

    assert (await _open(c, http, launch_token=launch["token"])).status_code == 401      # used up
    fresh = json.loads((tmp_path / "launch.json").read_text())["token"]
    assert fresh != launch["token"] and (await _open(c, http, launch_token=fresh)).status_code == 200
    assert (await http.post("/v1/auth/refresh", headers=WEB)).status_code == 200        # the cookie keeps it open


async def test_app_lock(desk):
    c, http = desk
    r = await _open(c, http, launch_token=c.desktop._token)
    h = {"Authorization": f"Bearer {r.json()['access_token']}", **WEB}
    assert (await http.put("/v1/auth/desktop/lock", json={"passphrase": "short"}, headers=h)).status_code == 400
    assert (await http.put("/v1/auth/desktop/lock", json={"passphrase": PASSPHRASE}, headers=h)).json()["app_lock"]
    assert (await http.get("/v1/auth/me", headers=h)).status_code == 200                 # this tab stays open

    locked = await _open(c, http, launch_token=c.desktop._token)                         # the token no longer opens it
    assert locked.status_code == 401 and locked.json()["error"]["code"] == "app_locked"
    assert (await _open(c, http, passphrase="wrong passphrase")).status_code == 401
    ok = await _open(c, http, passphrase=PASSPHRASE)
    assert ok.status_code == 200
    async with c.db.session() as s:
        from atlas.infra.db.repositories import TokenRepo
        session = await TokenRepo(s).session(ok.json()["session_id"])
        assert session.idle_s == c.settings.app_lock_idle_s                              # ends when left unused

    h2 = {"Authorization": f"Bearer {ok.json()['access_token']}", **WEB}
    bad = await http.put("/v1/auth/desktop/lock", json={"passphrase": None, "current_passphrase": "nope"}, headers=h2)
    assert bad.status_code == 401
    off = await http.put("/v1/auth/desktop/lock", json={"passphrase": None, "current_passphrase": PASSPHRASE}, headers=h2)
    assert off.json()["app_lock"] is False


async def test_existing_local_accounts_keep_their_data(db_url, tmp_path):
    """A local database from before desktop mode: its first admin becomes the owner."""
    c = Container(Settings(mode="local", data_dir=tmp_path, database_url=db_url))
    async with c.db.session() as s:
        users = UserRepo(s)
        await users.create(email="second@x.io", password_hash="h", role="user", scopes=[], created_at=2.0)
        first = await users.create(email="first@x.io", password_hash="h", role="admin", scopes=[], created_at=3.0)
        await s.commit()
        assert (await c.desktop.owner(s)).id == first.id
    await c.db.dispose()


@pytest.mark.parametrize("headers, status", [
    ({"host": "evil.example"}, 400),                                        # DNS rebinding: a site's name -> 127.0.0.1
    ({"origin": "https://evil.example"}, 403),                              # another site's page
    ({"origin": "null"}, 403),                                              # a sandboxed frame or a file
    ({"origin": "http://127.0.0.1:8000"}, 200),                             # our own page
    ({"host": "localhost:8000"}, 200),
])
async def test_only_this_computers_pages_get_in(desk, headers, status):
    _, http = desk
    assert (await http.get("/healthz", headers=headers)).status_code == status


def test_single_user_is_local_only(tmp_path):
    with pytest.raises(ValueError, match="local mode"):
        Settings(mode="cloud", single_user=True, database_url="postgresql+asyncpg://x/y", secret_key="k" * 32,
                 encryption_key="e", require_email_verification=False)


def test_serve_refuses_to_listen_on_the_network():
    from atlas.cli import serve
    with pytest.raises(SystemExit, match="only listens on this computer"):
        serve("0.0.0.0", 8000)

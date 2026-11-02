"""Accounts as a cloud deployment runs them: email verification, password reset, sessions you can
see and end, refresh-token theft detection, browser cookies, device tokens, key rotation, limits."""
import os
import re
import uuid

import httpx
import pytest

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.container import Container
from atlas.core.config import Settings
from atlas.infra.email import Email, MemoryMailer
from tests.conftest import DEMO_PLUGIN, PASSWORD

WEB = {"X-Atlas-Client": "web"}


@pytest.fixture
def mailer():
    return MemoryMailer()


@pytest.fixture
async def strict(db_url, tmp_path, mailer):
    """Cloud account rules on the test database: verification required, no first-user admin."""
    settings = Settings(mode="local", single_user=False, data_dir=tmp_path, database_url=db_url,
                        require_email_verification=True, first_user_admin=False)
    c = Container(settings, plugins=[DEMO_PLUGIN], retry_delay=0.0, mailer=mailer)
    await c.startup()
    app = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as http:
        http.c = c                                         # type: ignore[attr-defined]
        yield http
    await c.shutdown()


async def _mail(http, mailer, to: str, kind: str) -> str:
    await http.c.queue.drain()                             # emails go through the job queue
    for msg in reversed(mailer.sent):
        if msg.to == to and (m := re.search(rf"#{kind}=([\w-]+)", msg.text)):
            return m.group(1)
    raise AssertionError(f"no {kind} email to {to}: {[x.subject for x in mailer.sent]}")


async def _verified(http, mailer, email: str) -> None:
    assert (await http.post("/v1/auth/register", json={"email": email, "password": PASSWORD})).status_code == 201
    token = await _mail(http, mailer, email, "verify")
    assert (await http.post("/v1/auth/verify-email", json={"token": token})).status_code == 200


async def _login(http, email: str, password: str = PASSWORD, headers=None) -> dict:
    r = await http.post("/v1/auth/login", json={"email": email, "password": password}, headers=headers or {})
    assert r.status_code == 200, r.text
    out = r.json()
    out["h"] = {"Authorization": f"Bearer {out['access_token']}"}
    return out


async def test_signup_needs_a_confirmed_email_and_does_not_reveal_accounts(strict, mailer):
    r = await strict.post("/v1/auth/register", json={"email": "New@X.io", "password": PASSWORD})
    assert r.status_code == 201 and r.json() == {"status": "verification_sent"}
    blocked = await strict.post("/v1/auth/login", json={"email": "new@x.io", "password": PASSWORD})
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "email_not_verified"
    # wrong password says "invalid", not "unverified": no hint the account exists
    assert (await strict.post("/v1/auth/login", json={"email": "new@x.io", "password": "nope-nope-nope"})).status_code == 401

    token = await _mail(strict, mailer, "new@x.io", "verify")
    assert (await strict.post("/v1/auth/verify-email", json={"token": token})).json()["status"] == "verified"
    again = await strict.post("/v1/auth/verify-email", json={"token": token})
    assert again.status_code == 400 and again.json()["error"]["code"] == "invalid_link"     # single use
    me = (await strict.get("/v1/auth/me", headers=(await _login(strict, "new@x.io"))["h"])).json()
    assert me["email_verified"] and me["role"] == "user"                # first sign-up is not admin in cloud

    # signing up with a taken email looks the same from outside; the owner gets an email instead
    dup = await strict.post("/v1/auth/register", json={"email": "new@x.io", "password": PASSWORD})
    assert dup.status_code == 201 and dup.json() == {"status": "verification_sent"}
    await strict.c.queue.drain()
    assert mailer.sent[-1].subject == "You already have an Atlas account"


async def test_weak_passwords_and_bad_emails_are_refused(strict):
    for email, pw in (("a@x.io", "short"), ("a@x.io", "password123"), ("a@x.io", "aaaaaaaaaaaa"),
                      ("not-an-email", PASSWORD), ("alice123456@x.io", "alice123456")):
        assert (await strict.post("/v1/auth/register", json={"email": email, "password": pw})).status_code == 400


async def test_password_reset_signs_out_everything(strict, mailer):
    await _verified(strict, mailer, "r@x.io")
    a, b = await _login(strict, "r@x.io"), await _login(strict, "r@x.io")
    dev = (await strict.post("/v1/auth/devices", json={"name": "laptop"}, headers=a["h"])).json()
    dev_h = {"Authorization": f"Bearer {dev['device_token']}"}
    assert (await strict.get("/v1/auth/me", headers=dev_h)).status_code == 200

    unknown = await strict.post("/v1/auth/password/forgot", json={"email": "nobody@x.io"})
    assert unknown.status_code == 202
    assert (await strict.post("/v1/auth/password/forgot", json={"email": "r@x.io"})).status_code == 202
    token = await _mail(strict, mailer, "r@x.io", "reset")
    weak = await strict.post("/v1/auth/password/reset", json={"token": token, "password": "password123"})
    assert weak.status_code == 400                                      # refused, and the link still works
    new = "a-brand-new-passphrase"
    assert (await strict.post("/v1/auth/password/reset", json={"token": token, "password": new})).status_code == 200
    assert (await strict.post("/v1/auth/password/reset", json={"token": token, "password": new})).status_code == 400

    for h in (a["h"], b["h"], dev_h):
        assert (await strict.get("/v1/auth/me", headers=h)).status_code == 401
    assert (await strict.post("/v1/auth/refresh", json={"refresh_token": a["refresh_token"]})).status_code == 401
    assert (await strict.post("/v1/auth/login", json={"email": "r@x.io", "password": PASSWORD})).status_code == 401
    await _login(strict, "r@x.io", new)
    await strict.c.queue.drain()
    assert mailer.sent[-1].subject == "Your Atlas password was changed"


async def test_sessions_are_listed_and_can_be_ended(strict, mailer):
    await _verified(strict, mailer, "s@x.io")
    a = await _login(strict, "s@x.io", headers={"User-Agent": "Firefox"})
    b = await _login(strict, "s@x.io", headers={"User-Agent": "Atlas Desktop"})
    c = await _login(strict, "s@x.io")
    listed = (await strict.get("/v1/auth/sessions", headers=a["h"])).json()
    assert len(listed) == 3 and [x["current"] for x in listed].count(True) == 1
    assert {x["user_agent"] for x in listed} >= {"Firefox", "Atlas Desktop"}

    assert (await strict.delete(f"/v1/auth/sessions/{b['session_id']}", headers=a["h"])).status_code == 204
    assert (await strict.get("/v1/auth/me", headers=b["h"])).status_code == 401      # ended at once, not in 15 min
    assert (await strict.post("/v1/auth/refresh", json={"refresh_token": b["refresh_token"]})).status_code == 401

    out = (await strict.post("/v1/auth/logout-all", json={"keep_current": True}, headers=a["h"])).json()
    assert out["sessions_ended"] == 1
    assert (await strict.get("/v1/auth/me", headers=c["h"])).status_code == 401
    assert (await strict.get("/v1/auth/me", headers=a["h"])).status_code == 200
    await strict.post("/v1/auth/logout-all", headers=a["h"])
    assert (await strict.get("/v1/auth/me", headers=a["h"])).status_code == 401


async def test_reused_refresh_token_ends_the_session(strict, mailer, monkeypatch):
    await _verified(strict, mailer, "t@x.io")
    first = await _login(strict, "t@x.io")
    second = (await strict.post("/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})).json()
    # within the grace window (another tab refreshing at the same moment): refused, session kept
    race = await strict.post("/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert race.status_code == 401 and race.json()["error"]["code"] == "refresh_race"
    h = {"Authorization": f"Bearer {second['access_token']}"}
    assert (await strict.get("/v1/auth/me", headers=h)).status_code == 200
    # later: an old token coming back means someone copied it, so the whole session ends
    monkeypatch.setattr("atlas.services.auth.REFRESH_GRACE_S", -1)
    stolen = await strict.post("/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert stolen.status_code == 401 and stolen.json()["error"]["code"] == "session_ended"
    assert (await strict.get("/v1/auth/me", headers=h)).status_code == 401
    assert (await strict.post("/v1/auth/refresh", json={"refresh_token": second["refresh_token"]})).status_code == 401


async def test_browser_keeps_the_refresh_token_in_an_httponly_cookie(strict, mailer):
    await _verified(strict, mailer, "w@x.io")
    r = await strict.post("/v1/auth/login", json={"email": "w@x.io", "password": PASSWORD}, headers=WEB)
    assert "refresh_token" not in r.json()                              # page scripts never see it
    cookie = r.headers["set-cookie"].lower()
    assert "atlas_refresh=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert "path=/v1/auth" in cookie and r.headers["cache-control"] == "no-store"

    assert (await strict.post("/v1/auth/refresh")).status_code == 401  # cookie alone isn't enough (CSRF)
    renewed = await strict.post("/v1/auth/refresh", headers=WEB)
    assert renewed.status_code == 200 and "refresh_token" not in renewed.json()
    h = {"Authorization": f"Bearer {renewed.json()['access_token']}", **WEB}
    out = await strict.post("/v1/auth/logout", headers=h)
    assert out.status_code == 200 and 'atlas_refresh=""' in out.headers["set-cookie"]
    assert (await strict.get("/v1/auth/me", headers=h)).status_code == 401
    assert (await strict.post("/v1/auth/refresh", headers=WEB)).status_code == 401


async def test_device_tokens_are_listed_revoked_and_cannot_manage_the_account(strict, mailer):
    await _verified(strict, mailer, "d@x.io")
    me = await _login(strict, "d@x.io")
    dev = (await strict.post("/v1/auth/devices", json={"name": "desktop"}, headers=me["h"])).json()
    dev_h = {"Authorization": f"Bearer {dev['device_token']}"}
    listed = (await strict.get("/v1/auth/devices", headers=me["h"])).json()
    assert [d["name"] for d in listed] == ["desktop"] and "device_token" not in listed[0]
    for method, path in (("GET", "/v1/auth/sessions"), ("POST", "/v1/auth/logout-all"), ("POST", "/v1/auth/devices")):
        assert (await strict.request(method, path, headers=dev_h, json={"name": "x"})).status_code == 403
    assert (await strict.post("/v1/auth/devices", json={"name": "x", "scopes": ["admin"]},
                              headers=me["h"])).status_code == 400
    assert (await strict.delete(f"/v1/auth/devices/{dev['id']}", headers=me["h"])).status_code == 204
    assert (await strict.get("/v1/auth/me", headers=dev_h)).status_code == 401


async def test_changing_password_keeps_this_session_and_ends_the_others(strict, mailer):
    await _verified(strict, mailer, "p@x.io")
    a, b = await _login(strict, "p@x.io"), await _login(strict, "p@x.io")
    wrong = await strict.post("/v1/auth/password", json={"current_password": "not-my-password",
                                                         "new_password": "another-good-passphrase"}, headers=a["h"])
    assert wrong.status_code == 401
    ok = await strict.post("/v1/auth/password", json={"current_password": PASSWORD,
                                                      "new_password": "another-good-passphrase"}, headers=a["h"])
    assert ok.json()["other_sessions_ended"] == 1
    assert (await strict.get("/v1/auth/me", headers=a["h"])).status_code == 200
    assert (await strict.get("/v1/auth/me", headers=b["h"])).status_code == 401


async def test_signing_keys_rotate_without_signing_everyone_out(db_url, tmp_path):
    old, new = "o" * 40, "n" * 40

    def app(secret: str, previous: list[str]):
        s = Settings(mode="local", single_user=False, data_dir=tmp_path, database_url=db_url, secret_key=secret,
                     previous_secret_keys=previous)
        return create_app(Container(s), limiter=RateLimiter(6000, 500), run_startup=False)

    async def call(a, method, path, **kw):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=a), base_url="http://127.0.0.1") as http:
            return await http.request(method, path, **kw)

    await call(app(old, []), "POST", "/v1/auth/register", json={"email": "k@x.io", "password": PASSWORD})
    tok = (await call(app(old, []), "POST", "/v1/auth/login", json={"email": "k@x.io", "password": PASSWORD})).json()
    h = {"Authorization": f"Bearer {tok['access_token']}"}
    assert (await call(app(new, [old]), "GET", "/v1/auth/me", headers=h)).status_code == 200
    assert (await call(app(new, []), "GET", "/v1/auth/me", headers=h)).status_code == 401


async def test_sign_in_attempts_are_rate_limited_per_client(container):
    app = create_app(container, limiter=RateLimiter(6000, 500, rates={"auth": (1, 3)}), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as http:
        codes = [(await http.post("/v1/auth/login", json={"email": "x@x.io", "password": "whatever-123"})).status_code
                 for _ in range(4)]
    assert codes == [401, 401, 401, 429]


# ------------------------------------------------------------------ against the real services
REDIS_URL = os.getenv("ATLAS_TEST_REDIS_URL", "")
SMTP_HOST = os.getenv("ATLAS_TEST_SMTP_HOST", "")


@pytest.mark.skipif(not REDIS_URL, reason="set ATLAS_TEST_REDIS_URL (docker compose up -d redis)")
async def test_redis_limits_are_shared_between_api_replicas():
    from atlas.infra.ratelimit import RedisRateLimiter
    a, b = (RedisRateLimiter(REDIS_URL, rates={"auth": (1, 3)}) for _ in range(2))
    key = uuid.uuid4().hex
    try:
        await a.check(key, "auth")
        await b.check(key, "auth")
        await a.check(key, "auth")
        with pytest.raises(Exception, match="too many"):
            await b.check(key, "auth")                       # the other replica sees the same count
    finally:
        await a.close()
        await b.close()


@pytest.mark.skipif(not SMTP_HOST, reason="set ATLAS_TEST_SMTP_HOST (docker compose up -d mailpit)")
async def test_smtp_delivers_to_the_mail_server(tmp_path):
    from atlas.infra.email import SmtpMailer
    to = f"{uuid.uuid4().hex[:8]}@example.com"
    s = Settings(mode="local", single_user=False, data_dir=tmp_path, smtp_host=SMTP_HOST, smtp_port=1025)
    await SmtpMailer(s).send(Email(to=to, subject="Atlas SMTP check", text="hello"))
    async with httpx.AsyncClient() as http:
        found = (await http.get(f"http://{SMTP_HOST}:8025/api/v1/search", params={"query": f"to:{to}"})).json()
    assert found["messages_count"] == 1 and found["messages"][0]["Subject"] == "Atlas SMTP check"

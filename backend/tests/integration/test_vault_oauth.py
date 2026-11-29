"""The user's vault and signing in during a run, against a real OAuth 2.0 server (authorization
code + PKCE, refresh tokens, a protected API) running in-process. Atlas talks to it over HTTP
exactly as it would to Google: the browser hops are replayed by the test.

    sign in mid-run  -> the run pauses with a link -> provider consent -> callback -> run resumes itself
    expiry           -> the access token is renewed silently before the call
    revoked access   -> 401 -> one silent refresh -> the run carries on without the user
    revoked sign-in  -> 401 and refresh refused -> "reconnect" pause -> sign in again -> resumes
    API keys         -> a key form opened from the pause; expiry dates; a rejected key asks again
    abuse            -> a replayed callback, a link for another app, a tampered link are all refused
"""
import asyncio
import base64
import hashlib
import secrets
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI, Form, Header, Request
from fastapi.responses import JSONResponse, RedirectResponse

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.container import Container
from atlas.core.config import Settings
from atlas.domain.models import Binding, Risk, ToolCard
from atlas.infra.db.repositories import ConnectionRepo, OAuthProviderRepo
from atlas.infra.embeddings.providers import HashingEmbedder
from atlas.infra.llm.base import ScriptedLLM
from tests.conftest import signup

CLIENT_ID, CLIENT_SECRET = "atlas-client", "s3cret"


class Provider:
    """A minimal but real OAuth 2.0 authorization server plus a protected API."""

    def __init__(self) -> None:
        self.codes: dict[str, dict] = {}
        self.access: dict[str, float] = {}            # token -> expiry
        self.refresh: set[str] = set()
        self.grants: list[str] = []
        self.keys = {"key-123"}
        self.app = FastAPI()
        a = self.app

        @a.get("/authorize")
        async def authorize(request: Request):
            q = request.query_params
            assert q["client_id"] == CLIENT_ID and q["code_challenge_method"] == "S256" and q["response_type"] == "code"
            code = secrets.token_urlsafe(8)
            self.codes[code] = {"challenge": q["code_challenge"], "redirect_uri": q["redirect_uri"]}
            return RedirectResponse(f"{q['redirect_uri']}?code={code}&state={q['state']}", status_code=302)

        @a.post("/token")
        async def token(grant_type: str = Form(...), code: str = Form(""), redirect_uri: str = Form(""),
                        code_verifier: str = Form(""), refresh_token: str = Form(""), client_id: str = Form(""),
                        client_secret: str = Form("")):
            if (client_id, client_secret) != (CLIENT_ID, CLIENT_SECRET):
                return JSONResponse({"error": "invalid_client"}, 401)
            self.grants.append(grant_type)
            if grant_type == "authorization_code":
                c = self.codes.pop(code, None)
                challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
                if not c or c["redirect_uri"] != redirect_uri or c["challenge"] != challenge:
                    return JSONResponse({"error": "invalid_grant", "error_description": "bad code or PKCE"}, 400)
            elif grant_type == "refresh_token":
                if refresh_token not in self.refresh:
                    return JSONResponse({"error": "invalid_grant", "error_description": "refresh token revoked"}, 400)
            at, rt = f"at-{secrets.token_hex(4)}", f"rt-{secrets.token_hex(4)}"
            self.access[at] = time.time() + 3600
            self.refresh.add(rt)
            return {"access_token": at, "refresh_token": rt, "expires_in": 3600, "token_type": "Bearer", "scope": "profile"}

        @a.get("/api/me")
        async def me(authorization: str = Header("")):
            token = authorization.removeprefix("Bearer ")
            if self.access.get(token, 0) < time.time():
                return JSONResponse({"error": "invalid_token"}, 401)
            return {"name": "Venkat", "plan": "pro"}

        @a.get("/api/keyed")
        async def keyed(x_api_key: str = Header("")):
            return {"ok": True} if x_api_key in self.keys else JSONResponse({"error": "bad key"}, 401)

    def revoke_access(self) -> None:
        self.access.clear()

    def revoke_everything(self) -> None:
        self.access.clear()
        self.refresh.clear()


def tool(name: str, path: str, auth_ref: str, scheme: dict) -> ToolCard:
    return ToolCard(name=name, app=auth_ref, description=f"{name} on the test provider", capabilities=[name.replace("__", " ")],
                    risk=Risk.READ, source="catalog",
                    binding=Binding(kind="http", method="GET", endpoint=f"https://provider.test{path}",
                                    arg_placement="sections", auth_ref=auth_ref, auth_scheme=scheme))


@pytest.fixture
async def world(db_url, tmp_path):
    provider = Provider()
    settings = Settings(mode="local", single_user=False, data_dir=tmp_path, database_url=db_url, public_base_url="http://127.0.0.1")
    c = Container(settings, retry_delay=0.0)
    to_provider = httpx.AsyncClient(transport=httpx.ASGITransport(app=provider.app))
    c.oauth.http = to_provider                      # token exchange and refresh
    c.http_client = to_provider                      # tool calls
    await c.startup()
    async with c.db.session() as s:
        await OAuthProviderRepo(s).upsert("demoapp", display_name="Demo", authorize_url="https://provider.test/authorize",
                                          token_url="https://provider.test/token", scopes="profile",
                                          client_id=CLIENT_ID, client_secret_enc=c.cipher.encrypt(CLIENT_SECRET))
        await c.catalog.sync_shared(s, [
            tool("demoapp__whoami", "/api/me", "demoapp", {"type": "oauth2", "location": "header",
                                                            "name": "Authorization", "prefix": "Bearer"}),
            tool("keyapp__check", "/api/keyed", "keyapp", {"type": "api_key", "location": "header",
                                                           "name": "X-Api-Key", "prefix": None})], HashingEmbedder())
        await s.commit()
    app = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as http:
        me = await signup(http, "me@x.io")
        yield c, http, provider, to_provider, me
    await c.shutdown()


def plan_for(capability: str) -> dict:
    return {"needs": [], "goal": capability, "nodes": [{"id": "n1", "type": "tool", "capability": capability}]}


async def chat(c, http, me, capability):
    c.models.llm_override = lambda uid: ScriptedLLM({"plan": plan_for(capability)})
    return (await http.post("/v1/chat?wait=true", json={"session_id": "s1", "message": f"please {capability}"},
                            headers=me["headers"])).json()


async def until_done(http, me, run_id, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        r = (await http.get(f"/v1/runs/{run_id}", headers=me["headers"])).json()
        if r["status"] not in ("running", "queued"):
            return r
        await asyncio.sleep(0.05)
    return r


async def sign_in(http, to_provider, connect_url):
    """What the user's browser does: open the link, approve at the provider, land on the callback."""
    r = await http.get(urlparse(connect_url).path + "?" + urlparse(connect_url).query)
    assert r.status_code == 302 and r.headers["location"].startswith("https://provider.test/authorize")
    consent = await to_provider.get(r.headers["location"])
    assert consent.status_code == 302
    cb = urlparse(consent.headers["location"])
    return await http.get(f"{cb.path}?{cb.query}"), cb


async def test_sign_in_during_a_run_resumes_it_by_itself(world):
    c, http, provider, to_provider, me = world
    body = await chat(c, http, me, "demoapp whoami")
    assert body["status"] == "waiting" and body["pending"]["kind"] == "connect"
    assert body["pending"]["how"] == {"demoapp": "oauth"} and "Sign in to demoapp" in body["pending"]["message"]
    page, _ = await sign_in(http, to_provider, body["pending"]["connect_url"])
    assert page.status_code == 200 and "Signed in to Demo" in page.text and "continuing" in page.text   # its name
    done = await until_done(http, me, body["run_id"])
    assert done["status"] == "done", done
    vault = (await http.get("/v1/vault", headers=me["headers"])).json()
    entry = next(v for v in vault if v["auth_ref"] == "demoapp")
    assert entry["kind"] == "oauth2" and entry["status"] == "active" and entry["renews_automatically"]
    async with c.db.session() as s:                      # stored encrypted, never in the clear
        row = await ConnectionRepo(s, me["user_id"]).get("demoapp")
        assert row.secret_enc and not row.secret_enc.startswith("at-") and row.refresh_enc


async def test_expired_token_is_renewed_silently(world):
    c, http, provider, to_provider, me = world
    body = await chat(c, http, me, "demoapp whoami")
    await sign_in(http, to_provider, body["pending"]["connect_url"])
    await until_done(http, me, body["run_id"])
    async with c.db.session() as s:
        (await ConnectionRepo(s, me["user_id"]).get("demoapp")).expires_at = time.time() - 5
    again = await chat(c, http, me, "demoapp whoami")
    assert again["status"] == "done", again
    assert provider.grants.count("refresh_token") == 1


async def test_revoked_access_token_recovers_without_the_user(world):
    c, http, provider, to_provider, me = world
    body = await chat(c, http, me, "demoapp whoami")
    await sign_in(http, to_provider, body["pending"]["connect_url"])
    await until_done(http, me, body["run_id"])
    provider.revoke_access()                             # token dead, refresh token still valid
    again = await chat(c, http, me, "demoapp whoami")
    final = await until_done(http, me, again["run_id"])
    assert final["status"] == "done", final              # 401 -> silent refresh -> resumed by itself
    assert provider.grants.count("refresh_token") == 1


async def test_revoked_sign_in_asks_to_reconnect_and_then_resumes(world):
    c, http, provider, to_provider, me = world
    body = await chat(c, http, me, "demoapp whoami")
    await sign_in(http, to_provider, body["pending"]["connect_url"])
    await until_done(http, me, body["run_id"])
    provider.revoke_everything()
    again = await until_done(http, me, (await chat(c, http, me, "demoapp whoami"))["run_id"])
    assert again["status"] == "waiting" and again["pending"]["kind"] == "connect", again
    vault = {v["auth_ref"]: v for v in (await http.get("/v1/vault", headers=me["headers"])).json()}
    assert vault["demoapp"]["status"] in ("invalid", "expired") and vault["demoapp"]["last_error"]
    await sign_in(http, to_provider, again["pending"]["connect_url"])
    assert (await until_done(http, me, again["run_id"]))["status"] == "done"


async def test_api_key_form_expiry_and_rejected_key(world):
    c, http, provider, to_provider, me = world
    body = await chat(c, http, me, "keyapp check")
    assert body["pending"]["how"] == {"keyapp": "api_key"} and "API key" in body["pending"]["message"]
    link = urlparse(body["pending"]["connect_url"])
    form = await http.get(f"{link.path}?{link.query}")
    assert form.status_code == 200 and "type='password'" in form.text
    token = parse_qs(link.query)["t"][0]
    saved = await http.post(link.path, data={"t": token, "secret": "key-123", "expires_days": "30"})
    assert "keyapp connected" in saved.text
    assert (await until_done(http, me, body["run_id"]))["status"] == "done"
    entry = next(v for v in (await http.get("/v1/vault", headers=me["headers"])).json() if v["auth_ref"] == "keyapp")
    assert entry["kind"] == "api_key" and entry["status"] == "active" and entry["hint"] != "key-123"

    provider.keys.clear()                                 # the key was rotated on the provider's side
    bad = await until_done(http, me, (await chat(c, http, me, "keyapp check"))["run_id"])
    assert bad["status"] == "waiting" and "rejected the saved credential" in bad["pending"]["message"]
    provider.keys.add("key-456")
    r = await http.put("/v1/vault/keyapp", json={"secret": "key-456", "label": "rotated"}, headers=me["headers"])
    assert r.json()["resumed_runs"] == [bad["run_id"]]
    assert (await until_done(http, me, bad["run_id"]))["status"] == "done"

    await http.put("/v1/vault/keyapp", json={"secret": "key-456", "expires_at": time.time() + 3600}, headers=me["headers"])
    async with c.db.session() as s:                       # time passes: the date the user gave is reached
        (await ConnectionRepo(s, me["user_id"]).get("keyapp")).expires_at = time.time() - 1
    expired = await chat(c, http, me, "keyapp check")
    assert expired["status"] == "waiting" and expired["pending"]["kind"] == "connect"


async def test_replayed_callback_and_bad_links_are_refused(world):
    c, http, provider, to_provider, me = world
    body = await chat(c, http, me, "demoapp whoami")
    _, cb = await sign_in(http, to_provider, body["pending"]["connect_url"])
    replay = await http.get(f"{cb.path}?{cb.query}")
    assert replay.status_code == 400 and "already signed in to" in replay.text         # refused, but not alarming
    t = parse_qs(urlparse(body["pending"]["connect_url"]).query)["t"][0]
    assert "different app" in (await http.get(f"/v1/connect/keyapp?t={t}")).text
    assert "Link expired" in (await http.get(f"/v1/connect/demoapp?t={t[:-4]}abcd")).text

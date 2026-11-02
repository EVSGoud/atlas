"""End-to-end check of a running cloud stack (docker compose up -d): the web app and its proxy to the API,
sign-up email through SMTP, verify, browser sign-in with the cookie, a run through the worker, sessions,
reset, sign-out. Browser calls go through the web app; app calls (CLI, desktop) go to the API directly.

    python deploy/smoke.py [--web http://localhost:3000] [--api http://localhost:8080] [--mail http://localhost:8025]
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import uuid

import httpx

WEB = {"X-Atlas-Client": "web"}


def step(msg: str) -> None:
    print(f"  ok  {msg}")


def inbox(mail: str, to: str, kind: str, web: str, timeout: float = 20) -> str:
    """The token from the newest email of this kind, as delivered to the SMTP server."""
    end = time.time() + timeout
    while time.time() < end:
        found = httpx.get(f"{mail}/api/v1/search", params={"query": f"to:{to}"}).json()
        for m in found["messages"]:
            body = httpx.get(f"{mail}/api/v1/message/{m['ID']}").json()["Text"]
            if hit := re.search(rf"{re.escape(web.rstrip('/'))}/#{kind}=([\w-]+)", body):
                return hit.group(1)
        time.sleep(0.5)
    raise SystemExit(f"FAIL no {kind} email reached {to} within {timeout}s (is the worker running?)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default="http://localhost:3000")
    ap.add_argument("--api", default="http://localhost:8080")
    ap.add_argument("--mail", default="http://localhost:8025")
    a = ap.parse_args()
    email, pw = f"smoke-{uuid.uuid4().hex[:8]}@example.com", "smoke-test-passphrase"
    api = httpx.Client(base_url=a.web, timeout=20)          # what the browser talks to
    direct = httpx.Client(base_url=a.api, timeout=20)       # what the CLI and desktop app talk to

    page = api.get("/")
    assert page.status_code == 200 and 'src="app.js"' in page.text, page.text[:200]
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert 'apiBase: ""' in api.get("/config.js").text
    step("web app served by its own server, with a CSP and same-origin API config")

    for client in (api, direct):
        ready = client.get("/readyz").json()
        assert ready == {"status": "ok", "database": "ok", "redis": "ok"}, ready
    step(f"API ready directly and through the web app's proxy: {ready}")

    r = api.post("/v1/auth/register", json={"email": email, "password": pw})
    assert r.status_code == 201 and r.json() == {"status": "verification_sent"}, r.text
    r = api.post("/v1/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 403 and r.json()["error"]["code"] == "email_not_verified", r.text
    step("sign-up needs a confirmed email")

    token = inbox(a.mail, email, "verify", a.web)
    assert api.post("/v1/auth/verify-email", json={"token": token}).json()["status"] == "verified"
    step("verification email delivered over SMTP by the worker, linking to the web app; confirmed")

    r = api.post("/v1/auth/login", json={"email": email, "password": pw}, headers=WEB)
    assert r.status_code == 200 and "refresh_token" not in r.json(), r.text
    assert "httponly" in r.headers["set-cookie"].lower()
    h = {"Authorization": f"Bearer {r.json()['access_token']}", **WEB}
    me = api.get("/v1/auth/me", headers=h).json()
    assert me["role"] == "user" and me["email_verified"] and me["mode"] == "cloud", me
    step("browser sign-in: refresh token in an httpOnly cookie, access token in the body")

    r = api.post("/v1/auth/refresh", headers=WEB)
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['access_token']}", **WEB}
    step("cookie refresh rotates the session")

    run = api.post("/v1/chat", json={"session_id": "smoke", "message": "hello"}, headers=h).json()
    for _ in range(60):
        status = api.get(f"/v1/runs/{run['run_id']}", headers=h).json()["status"]
        if status not in ("queued", "planning", "running"):
            break
        time.sleep(0.5)
    assert status not in ("queued", "planning", "running"), f"run stuck in {status}: is the worker running?"
    step(f"chat run picked up by the worker through Redis (finished as '{status}')")

    app = direct.post("/v1/auth/login", json={"email": email, "password": pw}).json()
    assert len(api.get("/v1/auth/sessions", headers=h).json()) == 2
    api.delete(f"/v1/auth/sessions/{app['session_id']}", headers=h)
    assert direct.get("/v1/auth/me", headers={"Authorization": f"Bearer {app['access_token']}"}).status_code == 401
    step("app session (direct to the API) listed in the browser and ended remotely; its token stopped at once")

    assert api.post("/v1/auth/password/forgot", json={"email": email}).status_code == 202
    reset = inbox(a.mail, email, "reset", a.web)
    new_pw = "smoke-test-passphrase-2"
    assert api.post("/v1/auth/password/reset", json={"token": reset, "password": new_pw}).status_code == 200
    assert api.get("/v1/auth/me", headers=h).status_code == 401
    step("password reset by email signed every session out")

    r = api.post("/v1/auth/login", json={"email": email, "password": new_pw}, headers=WEB)
    h = {"Authorization": f"Bearer {r.json()['access_token']}", **WEB}
    assert api.post("/v1/auth/logout", headers=h).status_code == 200
    assert api.get("/v1/auth/me", headers=h).status_code == 401
    assert api.post("/v1/auth/refresh", headers=WEB).status_code == 401
    step("sign-out ended the session and cleared the cookie")

    codes = [api.post("/v1/auth/login", json={"email": "nobody@example.com", "password": "x" * 12}).status_code
             for _ in range(15)]
    assert 429 in codes, codes
    step(f"sign-in attempts through the proxy rate-limited in Redis: {codes}")
    print("cloud stack OK")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print(f"FAIL {e}")
        sys.exit(1)

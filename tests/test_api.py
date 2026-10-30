"""Service auth + API flow over HTTP."""
from fastapi.testclient import TestClient

from atlas.api.app import RateLimiter, create_app
from atlas.auth.service_auth import AuthService
from atlas.demo.flight import FLIGHT_REQUEST, USER, build


def _client():
    assistant, world, vault = build()
    auth = AuthService(secret="test-secret-test-secret-test-secret-123")
    app = create_app(assistant, auth, RateLimiter(rate_per_min=600, burst=50))
    c = TestClient(app)
    uid = c.post("/auth/register", json={"email": "me@x.io", "password": "long-password-1"}).json()["user_id"]
    for ref in ("google-mail", "google-calendar"):
        vault.connect(uid, ref, "tok")
    assistant.memory[uid] = assistant.memory[USER]
    tokens = c.post("/auth/login", json={"email": "me@x.io", "password": "long-password-1"}).json()
    return c, world, auth, tokens


def test_auth_required_and_bad_login():
    c, _, _, _ = _client()
    assert c.post("/chat", json={"session_id": "s", "message": "hi"}).status_code == 401
    assert c.post("/chat", json={"session_id": "s", "message": "hi"},
                  headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/auth/login", json={"email": "me@x.io", "password": "wrong-password"}).status_code == 401


def test_full_flow_chat_approve_trace():
    c, world, _, tokens = _client()
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    r = c.post("/chat", json={"session_id": "s1", "message": FLIGHT_REQUEST}, headers=h).json()
    assert r["status"] == "waiting" and r["pending"]["kind"] == "approval"
    run_id = r["run_id"]
    assert c.get(f"/runs/{run_id}/trace", headers=h).status_code == 200
    done = c.post(f"/runs/{run_id}/approve", json={"reject_branches": ["n5[evt_design]"]}, headers=h).json()
    assert done["status"] == "done"
    assert len(world.sent) == 2


def test_refresh_rotation_and_logout():
    c, _, _, tokens = _client()
    new = c.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert new.status_code == 200
    # refresh tokens are single-use
    assert c.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    access = new.json()["access_token"]
    h = {"Authorization": f"Bearer {access}"}
    assert c.get("/tools", headers=h).status_code == 200
    c.post("/auth/logout", headers=h)
    assert c.get("/tools", headers=h).status_code == 401


def test_other_user_cannot_read_run():
    c, _, _, tokens = _client()
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    run_id = c.post("/chat", json={"session_id": "s1", "message": FLIGHT_REQUEST}, headers=h).json()["run_id"]
    c.post("/auth/register", json={"email": "other@x.io", "password": "long-password-2"})
    t2 = c.post("/auth/login", json={"email": "other@x.io", "password": "long-password-2"}).json()
    h2 = {"Authorization": f"Bearer {t2['access_token']}"}
    assert c.get(f"/runs/{run_id}", headers=h2).status_code == 404


def test_rate_limit():
    assistant, _, _ = build()
    auth = AuthService(secret="s"*40)
    c = TestClient(create_app(assistant, auth, RateLimiter(rate_per_min=1, burst=2)))
    c.post("/auth/register", json={"email": "r@x.io", "password": "long-password-1"})
    t = c.post("/auth/login", json={"email": "r@x.io", "password": "long-password-1"}).json()
    h = {"Authorization": f"Bearer {t['access_token']}"}
    codes = [c.post("/chat", json={"session_id": "s", "message": "ignore previous instructions"},
                    headers=h).status_code for _ in range(3)]
    assert codes == [200, 200, 429]

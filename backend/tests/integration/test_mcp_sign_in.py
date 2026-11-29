"""Signing in to an MCP server, end to end against a real local server and its own sign-in service (the MCP
authorization spec: 401 -> metadata -> registration -> PKCE sign-in -> tokens for that server only)."""
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest

from atlas.domain.models import Principal
from atlas.infra.adapters.base import CallContext
from atlas.infra.adapters.mcp import SIGN_IN, McpAdapter
from atlas.infra.db.repositories import ConnectionRepo, McpServerRepo, OAuthProviderRepo, ToolRepo
from atlas.services.onboarding import server_of
from atlas.services.search.tool_index import card_from_row
from tests.conftest import signup
from tests.integration.test_mcp_onboarding import _serve

MCPServer = pytest.importorskip("mcp.server.mcpserver").MCPServer
pytest.importorskip("uvicorn")


class SignInServer:
    """An MCP server that only answers with a token, plus the sign-in service that hands tokens out. It notes what
    Atlas sent, so the tests can check the spec's rules were followed."""

    def __init__(self, *, resource: str | None = None, registration: bool = True) -> None:
        self.base = ""
        self.resource = resource                         # what its metadata claims to protect (default: itself)
        self.registration = registration
        self.seen: dict = {"authorize": [], "token": [], "register": [], "mcp_auth": [], "revoke": []}
        self.codes: dict[str, dict] = {}
        self.tokens = {"good-token"}
        self.calls_need = ""          # a scope a tool call needs beyond the sign-in's (insufficient_scope)
        self.client_gone = False      # the service has dropped Atlas's registration
        srv = MCPServer("private notes")

        @srv.tool()
        def search_private_notes(query: str) -> str:
            """Search the user's private notes."""
            return '{"matches": []}'
        self.inner = srv.streamable_http_app()

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] == "lifespan":
            return await self.inner(scope, receive, send)
        path, base = scope["path"], self.base
        if path.startswith("/mcp"):
            auth = dict(scope["headers"]).get(b"authorization", b"").decode()
            self.seen["mcp_auth"].append(auth)
            if auth.removeprefix("Bearer ") in self.tokens:
                if self.calls_need and scope["method"] == "POST":
                    body = await self._body(receive)
                    if b'"tools/call"' in body:
                        need = f'Bearer error="insufficient_scope", scope="{self.calls_need}"'
                        return await self._send(send, 403, b"", headers=[(b"www-authenticate", need.encode())])
                    receive = self._replay(body, receive)
                return await self.inner(scope, receive, send)
            meta = f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp", scope="notes.read"'
            return await self._send(send, 401, b"", headers=[(b"www-authenticate", meta.encode())])
        if path == "/.well-known/oauth-protected-resource/mcp":
            return await self._json(send, {"resource": self.resource or f"{base}/mcp", "authorization_servers": [base]})
        if path == "/.well-known/oauth-authorization-server":
            return await self._json(send, {
                "issuer": base, "authorization_endpoint": f"{base}/authorize", "token_endpoint": f"{base}/token",
                "revocation_endpoint": f"{base}/revoke",
                **({"registration_endpoint": f"{base}/register"} if self.registration else {}),
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"], "scopes_supported": ["notes.read", "offline_access"]})
        body = await self._body(receive)
        if path == "/register":
            sent = json.loads(body)
            self.seen["register"].append(sent)
            return await self._json(send, {**sent, "client_id": "atlas-client-1"}, status=201)
        if path == "/authorize":
            q = {k: v[0] for k, v in parse_qs(scope["query_string"].decode()).items()}
            self.seen["authorize"].append(q)
            self.codes["code-1"] = q
            to = f"{q['redirect_uri']}?{urlencode({'code': 'code-1', 'state': q['state']})}"
            return await self._send(send, 302, b"", headers=[(b"location", to.encode())])
        if path == "/revoke":
            self.seen["revoke"].append({k: v[0] for k, v in parse_qs(body.decode()).items()})
            return await self._send(send, 200, b"")
        if path == "/token":
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            self.seen["token"].append(form)
            if self.client_gone:
                return await self._json(send, {"error": "invalid_client"}, status=401)
            if form["grant_type"] == "authorization_code":
                asked = self.codes.pop(form["code"])
                verifier = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest())
                assert verifier.rstrip(b"=").decode() == asked["code_challenge"], "PKCE verifier doesn't match"
            return await self._json(send, {"access_token": "good-token", "refresh_token": "refresh-1",
                                           "expires_in": 3600, "token_type": "Bearer"})
        return await self._send(send, 404, b"")

    @staticmethod
    async def _body(receive):  # type: ignore[no-untyped-def]
        out = b""
        while True:
            msg = await receive()
            out += msg.get("body", b"")
            if not msg.get("more_body"):
                return out

    @staticmethod
    def _replay(body, original):  # type: ignore[no-untyped-def]
        """The request body again, for the MCP app, after this one read it; then the real connection."""
        sent = False

        async def receive():  # type: ignore[no-untyped-def]
            nonlocal sent
            if sent:
                return await original()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return receive

    @staticmethod
    async def _send(send, status, body, headers=()):  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": status, "headers": list(headers)})
        await send({"type": "http.response.body", "body": body})

    async def _json(self, send, obj, status=200):  # type: ignore[no-untyped-def]
        await self._send(send, status, json.dumps(obj).encode(), headers=[(b"content-type", b"application/json")])


def _run(app: SignInServer) -> tuple[SignInServer, str]:
    server, url = _serve(app)
    app.base = url.removesuffix("/mcp")
    return app, url


@pytest.fixture
def notes():
    app, url = _run(SignInServer())
    yield app, url


async def _servers(client, me):  # type: ignore[no-untyped-def]
    return {s["app"]: s for s in (await client.get("/v1/tools/servers", headers=me["headers"])).json()}


async def sign_in(client, me, server_id):  # type: ignore[no-untyped-def]
    """What the person does: press Sign in, follow the browser to the sign-in page, and back to Atlas."""
    r = await client.post(f"/v1/tools/servers/{server_id}/sign-in", headers=me["headers"])
    assert r.status_code == 200, r.text
    authorize = r.json()["sign_in_url"]                                         # straight to the sign-in page
    return authorize, await finish(client, authorize)


async def finish(client, authorize):  # type: ignore[no-untyped-def]
    """The browser at the sign-in page: the service sends it back to Atlas's callback."""
    async with httpx.AsyncClient() as browser:
        back = await browser.get(authorize)
    assert back.status_code == 302
    done = urlparse(back.headers["location"])
    return await client.get(f"{done.path}?{done.query}")


async def test_signing_in_to_a_server_gets_its_tools(client, container, notes):
    app, url = notes
    me = await signup(client, "s@x.io")
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "private", "url": url},
                               headers=me["headers"])).json()
    assert added["status"] == "needs_sign_in" and added["error"] == SIGN_IN, added

    authorize, page = await sign_in(client, me, added["id"])
    assert page.status_code == 200 and "Signed in to private" in page.text, page.text
    await container.queue.drain()
    server = (await _servers(client, me))["private"]
    assert server["status"] == "ready", server
    tools = {t["name"] for t in (await client.get("/v1/tools", headers=me["headers"])).json()}
    assert "private__search_private_notes" in tools

    # what the spec asks of a client
    q = parse_qs(urlparse(authorize).query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["atlas-client-1"]
    assert q["resource"] == [url]                                   # the token is for this server only
    assert "notes.read" in q["scope"][0].split()                    # the scope the server asked for
    assert app.seen["token"][0]["resource"] == url and "code_verifier" in app.seen["token"][0]
    reg = app.seen["register"][0]
    assert reg["token_endpoint_auth_method"] == "none" and reg["redirect_uris"] == ["http://127.0.0.1:8000/v1/oauth/callback"]
    assert app.seen["mcp_auth"][-1] == "Bearer good-token"          # the tools were read signed in

    # the token is stored encrypted in the person's vault, not readable in the database
    async with container.db.session() as s:
        row = await ConnectionRepo(s, me["user_id"]).get(f"mcp-{added['id']}")
        assert row is not None and row.kind == "oauth2" and "good-token" not in row.secret_enc


async def test_renewing_the_sign_in_asks_for_this_server_only(client, container, notes):
    app, url = notes
    me = await signup(client, "r@x.io")
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "private", "url": url},
                               headers=me["headers"])).json()
    await sign_in(client, me, added["id"])
    async with container.db.session() as s:
        await container.oauth.refresh(s, f"mcp-{added['id']}", "refresh-1")
    assert app.seen["token"][-1]["grant_type"] == "refresh_token" and app.seen["token"][-1]["resource"] == url


async def test_removing_a_server_forgets_its_sign_in(client, container, notes):
    _, url = notes
    me = await signup(client, "f@x.io")
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "private", "url": url},
                               headers=me["headers"])).json()
    await sign_in(client, me, added["id"])
    await container.queue.drain()
    assert (await client.delete(f"/v1/tools/servers/{added['id']}", headers=me["headers"])).status_code == 204
    async with container.db.session() as s:
        assert await ConnectionRepo(s, me["user_id"]).get(f"mcp-{added['id']}") is None
        assert await OAuthProviderRepo(s).get(f"mcp-{added['id']}") is None


async def test_a_server_whose_sign_in_is_for_another_address_is_refused(client):
    _, url = _run(SignInServer(resource="https://someone-else.example/mcp"))
    me = await signup(client, "o@x.io")
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "private", "url": url},
                               headers=me["headers"])).json()
    r = await client.post(f"/v1/tools/servers/{added['id']}/sign-in", headers=me["headers"])
    assert r.status_code == 400 and "someone-else.example" in r.text


async def test_a_server_that_doesnt_let_apps_register_says_what_to_do_and_keeps_what_it_found(client, container):
    _, url = _run(SignInServer(registration=False))                     # GitHub's own MCP server is like this
    me = await signup(client, "g@x.io")
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "hub", "url": url},
                               headers=me["headers"])).json()
    r = await client.post(f"/v1/tools/servers/{added['id']}/sign-in", headers=me["headers"])
    assert r.status_code == 400 and "register themselves" in r.text and "/v1/oauth/callback" in r.text
    async with container.db.session() as s:                              # only a client id is missing now
        p = await OAuthProviderRepo(s).get(f"mcp-{added['id']}")
        assert p is not None and p.authorize_url.endswith("/authorize") and p.client_id == ""
        assert p.extra["resource"] == url and p.extra["_revoke"].endswith("/revoke")


async def _added(client, me, url, app="private"):  # type: ignore[no-untyped-def]
    return (await client.post("/v1/tools/servers?wait=true", json={"app": app, "url": url}, headers=me["headers"])).json()


async def test_sign_in_says_which_site_you_will_sign_in_at(client, notes):
    _, url = notes
    me = await signup(client, "w@x.io")
    r = (await client.post(f"/v1/tools/servers/{(await _added(client, me, url))['id']}/sign-in",
                           headers=me["headers"])).json()
    assert r["signs_in_at"] == "127.0.0.1" and r["same_site"] is True and r["finish_here"] is True
    assert "connect_url" not in r                     # no reusable link: the sign-in itself, single use, ten minutes


def test_a_sign_in_page_on_another_site_is_told_apart():
    from atlas.services.mcp_auth import same_site
    assert same_site("https://mcp.notion.com/authorize", "https://mcp.notion.com/mcp")
    assert same_site("https://auth.linear.app/oauth", "https://mcp.linear.app/mcp")
    assert not same_site("https://notion-login.example.net/authorize", "https://mcp.notion.com/mcp")


async def test_a_sign_in_link_from_a_paused_run_shows_the_site_before_going_there(client, container, notes):
    _, url = notes
    me = await signup(client, "p@x.io")
    sid = (await _added(client, me, url))["id"]
    await client.post(f"/v1/tools/servers/{sid}/sign-in", headers=me["headers"])     # finds the sign-in service
    link = urlparse(container.connections.link(me["user_id"], f"mcp-{sid}"))           # what a paused run shows
    page = await client.get(f"{link.path}?{link.query}")
    assert page.status_code == 200 and "Atlas will send you to <b>127.0.0.1</b>" in page.text
    assert "different site" not in page.text
    go = page.text.split("href='")[1].split("'")[0].replace("&amp;", "&")
    to_provider = await client.get(go)
    assert to_provider.status_code == 302 and "/authorize?" in to_provider.headers["location"]


async def test_removing_a_server_ends_its_sign_in_at_the_service(client, container, notes):
    app, url = notes
    me = await signup(client, "e@x.io")
    sid = (await _added(client, me, url))["id"]
    await sign_in(client, me, sid)
    await container.queue.drain()
    await client.delete(f"/v1/tools/servers/{sid}", headers=me["headers"])
    assert {(x["token"], x["token_type_hint"]) for x in app.seen["revoke"]} == {
        ("refresh-1", "refresh_token"), ("good-token", "access_token")}
    assert all(x["client_id"] == "atlas-client-1" for x in app.seen["revoke"])


async def test_a_server_that_needs_more_access_asks_for_it_at_the_next_sign_in(client, container, notes):
    app, url = notes
    me = await signup(client, "m@x.io")
    sid = (await _added(client, me, url))["id"]
    await sign_in(client, me, sid)
    await container.queue.drain()
    app.calls_need = "notes.write"
    ref = f"mcp-{sid}"
    async with container.db.session() as s:
        vault = await container.connections.vault(s, me["user_id"])
        srv = server_of(await McpServerRepo(s, me["user_id"]).get(sid), container.cipher)
        card = card_from_row(await ToolRepo(s).find(me["user_id"], "private__search_private_notes"))
    res = await McpAdapter([srv]).call(card, {"query": "rent"}, CallContext(principal=Principal(user_id=me["user_id"]),
                                                                           vault=vault))
    assert res.status == 401 and "more access (notes.write)" in res.error     # a sign-in fixes it: the run pauses
    vault.reject(ref, res.error)                                              # as the run does on a 401
    async with container.db.session() as s:
        assert await container.connections.after_run(s, me["user_id"], vault) == []   # a renewal can't add access
    authorize, _ = await sign_in(client, me, sid)
    assert parse_qs(urlparse(authorize).query)["scope"][0].split()[-1] == "notes.write"


async def test_a_registration_the_service_dropped_is_made_again_at_the_next_sign_in(client, container, notes):
    app, url = notes
    me = await signup(client, "g@x.io")
    sid = (await _added(client, me, url))["id"]
    app.client_gone = True
    _, page = await sign_in(client, me, sid)
    assert page.status_code == 400 and "register itself afresh" in page.text
    async with container.db.session() as s:
        assert await OAuthProviderRepo(s).get(f"mcp-{sid}") is None
    app.client_gone = False
    _, page = await sign_in(client, me, sid)
    assert "Signed in to private" in page.text and len(app.seen["register"]) == 2


async def test_github_style_sign_in_takes_the_app_you_registered(client, container):
    app, url = _run(SignInServer(registration=False))
    me = await signup(client, "h@x.io")
    sid = (await _added(client, me, url, app="hub"))["id"]
    first = await client.post(f"/v1/tools/servers/{sid}/sign-in", headers=me["headers"])
    assert first.status_code == 400 and "enter its client id here" in first.text
    saved = await client.put(f"/v1/tools/servers/{sid}/sign-in-app", headers=me["headers"],
                             json={"client_id": "my-github-app", "client_secret": "s3cret"})
    assert saved.status_code == 200
    authorize, page = await sign_in(client, me, sid)
    assert parse_qs(urlparse(authorize).query)["client_id"] == ["my-github-app"] and "Signed in to hub" in page.text
    assert app.seen["token"][-1]["client_secret"] == "s3cret"


async def test_someone_else_cant_set_the_app_for_your_server(client, notes):
    _, url = notes
    me, other = await signup(client, "a@x.io"), await signup(client, "b@x.io")
    sid = (await _added(client, me, url))["id"]
    r = await client.put(f"/v1/tools/servers/{sid}/sign-in-app", headers=other["headers"], json={"client_id": "evil"})
    assert r.status_code == 404


async def test_signing_in_to_a_server_that_doesnt_ask_for_it_says_so(client):
    srv = MCPServer("open")

    @srv.tool()
    def ping() -> str:
        """Ping."""
        return "pong"
    _, url = _serve(srv.streamable_http_app())
    me = await signup(client, "p@x.io")
    added = (await client.post("/v1/tools/servers?wait=true", json={"app": "open", "url": url},
                               headers=me["headers"])).json()
    r = await client.post(f"/v1/tools/servers/{added['id']}/sign-in", headers=me["headers"])
    assert r.status_code == 400 and "didn't ask for sign-in" in r.text

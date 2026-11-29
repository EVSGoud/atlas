"""OAuth 2.0 sign-in for app connections (authorization code + PKCE), and token refresh.

Provider endpoints come from the oauth_providers table (filled by catalog imports such as ACI,
or by an admin). The OAuth client (id + secret) is the one the operator registered with that
provider; it can also come from ATLAS_OAUTH_CLIENTS. Each sign-in has a single-use, short-lived
state that ties the provider's callback to one user and one app.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.errors import BadRequest
from atlas.core.security import Cipher
from atlas.infra.db.repositories import OAuthProviderRepo, OAuthStateRepo

STATE_TTL_S = 600


class OAuthError(Exception):
    def __init__(self, message: str, code: str = "", auth_ref: str = "") -> None:
        super().__init__(message)
        self.code = code                     # the OAuth error code, e.g. invalid_client (RFC 6749 5.2)
        self.auth_ref = auth_ref             # which sign-in it was, when known


# the sign-in service doesn't know Atlas's registration any more: it has to register again (an MCP server's own)
CLIENT_GONE = {"invalid_client", "unauthorized_client"}


def union_scopes(have: str, more: str) -> str:
    """Two space-separated scope lists merged, in order, without repeats."""
    return " ".join(dict.fromkeys(have.split() + more.split()))


@dataclass
class Provider:
    auth_ref: str
    display_name: str
    authorize_url: str
    token_url: str
    refresh_url: str
    scopes: str
    client_id: str
    client_secret: str
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def resource(self) -> str:
        """For an MCP server, its address: a token is asked for that server only (RFC 8707)."""
        return str(self.extra.get("resource") or "")

    @property
    def ready(self) -> bool:
        """Whether sign-in can start: the addresses and a client id are known."""
        return bool(self.authorize_url and self.token_url and self.client_id)


@dataclass
class Tokens:
    access_token: str
    refresh_token: str = ""
    expires_at: float | None = None
    scopes: str = ""


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


class OAuthService:
    def __init__(self, settings: Settings, cipher: Cipher, http: httpx.AsyncClient | None = None) -> None:
        self.settings, self.cipher = settings, cipher
        self.http = http or httpx.AsyncClient(timeout=20)

    @property
    def redirect_uri(self) -> str:
        """Where sign-in services send the browser back to (/v1/oauth/callback on this server)."""
        return self.settings.public_base_url.rstrip("/") + "/v1/oauth/callback"

    async def provider(self, s: AsyncSession, auth_ref: str) -> Provider | None:
        """How to sign in to an app: from the database, overridden by the server's settings. None if it isn't set up."""
        row = await OAuthProviderRepo(s).get(auth_ref)
        env = (self.settings.oauth_clients or {}).get(auth_ref, {})
        if row is None and not env.get("authorize_url"):
            return None
        get = lambda k, default="": env.get(k) or (getattr(row, k, "") if row else "") or default  # noqa: E731
        secret = env.get("client_secret") or (self.cipher.decrypt(row.client_secret_enc) if row and row.client_secret_enc else "")
        return Provider(auth_ref=auth_ref, display_name=get("display_name", auth_ref), authorize_url=get("authorize_url"),
                        token_url=get("token_url"), refresh_url=get("refresh_url") or get("token_url"),
                        scopes=get("scopes"), client_id=get("client_id"), client_secret=secret,
                        extra={**(row.extra if row else {}), **env.get("extra", {})})

    async def ready_providers(self, s: AsyncSession) -> set[str]:
        """The apps sign-in is ready for."""
        refs = {r.auth_ref for r in await OAuthProviderRepo(s).list()} | set(self.settings.oauth_clients or {})
        out = set()
        for ref in refs:
            p = await self.provider(s, ref)
            if p and p.ready:
                out.add(ref)
        return out

    async def listed(self, s: AsyncSession) -> list[dict[str, Any]]:
        """Apps an admin has set up sign-in for. An MCP server's sign-in (mcp-…) isn't listed: it belongs to whoever
        added the server, and is set up from that server's own screen."""
        ready = await self.ready_providers(s)
        return [{"app": r.auth_ref, "name": r.display_name or r.auth_ref, "scopes": r.scopes,
                 "sign_in_ready": r.auth_ref in ready}
                for r in await OAuthProviderRepo(s).list() if not r.auth_ref.startswith("mcp-")]

    async def configure(self, s: AsyncSession, auth_ref: str, *, client_id: str, client_secret: str = "",
                        **endpoints: Any) -> None:
        """An admin's OAuth client for an app. A new app needs its sign-in addresses; a known one keeps its own
        unless given new ones. `endpoints` left as None aren't changed."""
        repo = OAuthProviderRepo(s)
        if await repo.get(auth_ref) is None and not (endpoints.get("authorize_url") and endpoints.get("token_url")):
            raise BadRequest(f"no known sign-in endpoints for {auth_ref}: give authorize_url and token_url")
        fields: dict[str, Any] = {"client_id": client_id}
        if client_secret:
            fields["client_secret_enc"] = self.cipher.encrypt(client_secret)
        await repo.upsert(auth_ref, **fields, **{k: v for k, v in endpoints.items() if v is not None})

    async def set_client(self, s: AsyncSession, auth_ref: str, client_id: str, client_secret: str) -> bool:
        """The client id (and secret) for a sign-in whose addresses are already known. False if they aren't."""
        row = await OAuthProviderRepo(s).get(auth_ref)
        if row is None or not row.authorize_url:
            return False
        row.client_id = client_id.strip()
        row.client_secret_enc = self.cipher.encrypt(client_secret.strip()) if client_secret.strip() else ""
        return True

    async def drop(self, s: AsyncSession, auth_ref: str) -> bool:
        """Forget a sign-in's setup. True if there was one."""
        row = await OAuthProviderRepo(s).get(auth_ref)
        if row is None:
            return False
        await s.delete(row)
        return True

    async def forget_registration(self, s: AsyncSession, auth_ref: str) -> bool:
        """An MCP server's sign-in service dropped Atlas's registration: forget it, so the next Sign in registers again
        instead of failing the same way every time. Only Atlas's own registrations (mcp-…); an admin's stays."""
        if not auth_ref.startswith("mcp-") or not await self.drop(s, auth_ref):
            return False
        await s.commit()
        return True

    async def started_by(self, s: AsyncSession, state: str) -> str:
        """The sign-in a callback belongs to (its auth_ref), or "" if Atlas didn't start it."""
        row = await OAuthStateRepo.peek(s, state)
        return row.auth_ref if row is not None else ""

    async def save_discovered(self, s: AsyncSession, auth_ref: str, name: str, setup: Any) -> None:
        """Sign-in found by discovery (an MCP server, services/mcp_auth.py): stored like any provider."""
        await OAuthProviderRepo(s).upsert(
            auth_ref, display_name=name[:100], authorize_url=setup.authorize_url, token_url=setup.token_url,
            refresh_url=setup.token_url, scopes=setup.scopes, client_id=setup.client_id[:300],
            client_secret_enc=self.cipher.encrypt(setup.client_secret) if setup.client_secret else "",
            # extra goes on the sign-in page's address, except keys starting with "_": they're Atlas's own notes
            extra={"resource": setup.resource, **({"_revoke": setup.revoke_url} if setup.revoke_url else {})})

    async def add_scopes(self, s: AsyncSession, auth_ref: str, more: str) -> None:
        """A server asked for more access than the sign-in has: the next sign-in asks for it too."""
        row = await OAuthProviderRepo(s).get(auth_ref)
        if row is not None and more:
            row.scopes = union_scopes(row.scopes or "", more)

    async def revoke(self, s: AsyncSession, auth_ref: str, token: str, hint: str) -> bool:
        """Tell the sign-in service a token is no longer used (RFC 7009), where it says how. Best effort: removing a
        server never waits on, or fails because of, the service."""
        p = await self.provider(s, auth_ref)
        url = str((p.extra if p else {}).get("_revoke") or "")
        if not (p and url and token):
            return False
        try:
            r = await self.http.post(url, data={k: v for k, v in {"token": token, "token_type_hint": hint,
                                     "client_id": p.client_id, "client_secret": p.client_secret}.items() if v})
            return r.status_code < 400
        except httpx.HTTPError:
            return False

    async def begin(self, s: AsyncSession, user_id: str, auth_ref: str, scopes: str | None = None) -> str:
        """Create a sign-in attempt and return the provider URL to send the user to."""
        p = await self.provider(s, auth_ref)
        if p is None or not p.ready:
            raise BadRequest(f"sign-in for {auth_ref} isn't set up: an admin must add its OAuth client")
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        scope = scopes if scopes is not None else p.scopes
        await OAuthStateRepo(s, user_id).create(state, auth_ref, verifier, scope)
        query = {"response_type": "code", "client_id": p.client_id, "redirect_uri": self.redirect_uri, "state": state,
                 "code_challenge": _challenge(verifier), "code_challenge_method": "S256",
                 **{k: v for k, v in p.extra.items() if not k.startswith("_")}}
        if scope:
            query["scope"] = scope
        sep = "&" if "?" in p.authorize_url else "?"
        return f"{p.authorize_url}{sep}{urlencode(query)}"

    async def finish(self, s: AsyncSession, state: str, code: str) -> tuple[str, str, Tokens]:
        """The provider redirected back: check the state, exchange the code. Returns (user, app, tokens)."""
        row = await OAuthStateRepo.consume(s, state, STATE_TTL_S)
        if row is None:
            raise OAuthError("this sign-in link has expired or was already used; start again from the app")
        p = await self.provider(s, row.auth_ref)
        if p is None or not p.ready:
            raise OAuthError(f"sign-in for {row.auth_ref} is no longer set up")
        try:
            tokens = await self._token_request(p.token_url, {
                "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
                "client_id": p.client_id, "client_secret": p.client_secret, "code_verifier": row.verifier,
                "resource": p.resource}, row.scopes)
        except OAuthError as e:
            e.auth_ref = row.auth_ref
            raise
        return row.user_id, row.auth_ref, tokens

    async def refresh(self, s: AsyncSession, auth_ref: str, refresh_token: str) -> Tokens:
        """New tokens from a refresh token."""
        p = await self.provider(s, auth_ref)
        if p is None or not p.ready:
            raise OAuthError(f"sign-in for {auth_ref} isn't set up")
        t = await self._token_request(p.refresh_url, {
            "grant_type": "refresh_token", "refresh_token": refresh_token,
            "client_id": p.client_id, "client_secret": p.client_secret, "resource": p.resource}, "")
        return Tokens(t.access_token, t.refresh_token or refresh_token, t.expires_at, t.scopes)  # some providers don't rotate

    async def _token_request(self, url: str, data: dict[str, str], scopes: str) -> Tokens:
        try:
            r = await self.http.post(url, data={k: v for k, v in data.items() if v},
                                     headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise OAuthError(f"couldn't reach the sign-in server: {e}") from e
        try:
            body = r.json()
        except ValueError:                                   # e.g. GitHub's form-encoded default
            from urllib.parse import parse_qsl
            body = dict(parse_qsl(r.text))
        if r.status_code >= 400 or "access_token" not in body:
            raise OAuthError(f"sign-in failed: {body.get('error_description') or body.get('error') or r.status_code}",
                             code=str(body.get("error") or ""))
        expires_in = body.get("expires_in")
        return Tokens(access_token=str(body["access_token"]), refresh_token=str(body.get("refresh_token") or ""),
                      expires_at=time.time() + float(expires_in) if expires_in else None,
                      scopes=str(body.get("scope") or scopes))

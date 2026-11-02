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
    pass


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
    def ready(self) -> bool:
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
        return self.settings.public_base_url.rstrip("/") + "/v1/oauth/callback"

    async def provider(self, s: AsyncSession, auth_ref: str) -> Provider | None:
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
        refs = {r.auth_ref for r in await OAuthProviderRepo(s).list()} | set(self.settings.oauth_clients or {})
        out = set()
        for ref in refs:
            p = await self.provider(s, ref)
            if p and p.ready:
                out.add(ref)
        return out

    async def begin(self, s: AsyncSession, user_id: str, auth_ref: str, scopes: str | None = None) -> str:
        """Create a sign-in attempt and return the provider URL to send the user to."""
        p = await self.provider(s, auth_ref)
        if p is None or not p.ready:
            raise BadRequest(f"sign-in for {auth_ref} isn't set up: an admin must add its OAuth client")
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        scope = scopes if scopes is not None else p.scopes
        await OAuthStateRepo(s, user_id).create(state, auth_ref, verifier, scope)
        query = {"response_type": "code", "client_id": p.client_id, "redirect_uri": self.redirect_uri, "state": state,
                 "code_challenge": _challenge(verifier), "code_challenge_method": "S256", **p.extra}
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
        tokens = await self._token_request(p.token_url, {
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
            "client_id": p.client_id, "client_secret": p.client_secret, "code_verifier": row.verifier}, row.scopes)
        return row.user_id, row.auth_ref, tokens

    async def refresh(self, s: AsyncSession, auth_ref: str, refresh_token: str) -> Tokens:
        p = await self.provider(s, auth_ref)
        if p is None or not p.ready:
            raise OAuthError(f"sign-in for {auth_ref} isn't set up")
        t = await self._token_request(p.refresh_url, {
            "grant_type": "refresh_token", "refresh_token": refresh_token,
            "client_id": p.client_id, "client_secret": p.client_secret}, "")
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
            raise OAuthError(f"sign-in failed: {body.get('error_description') or body.get('error') or r.status_code}")
        expires_in = body.get("expires_in")
        return Tokens(access_token=str(body["access_token"]), refresh_token=str(body.get("refresh_token") or ""),
                      expires_at=time.time() + float(expires_in) if expires_in else None,
                      scopes=str(body.get("scope") or scopes))

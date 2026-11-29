"""The user's vault: credentials for the apps their tools use.

Kinds:
    api_key / token   the user pastes it (optionally with an expiry date); stored encrypted
    oauth2            Atlas ran the sign-in; access + refresh tokens stored encrypted, refreshed
                      automatically shortly before they expire (and right after an API rejects them)
    nango             Nango holds the OAuth token; Atlas fetches a fresh one per run

Each credential has a status: active, expired (past its expiry, or a refresh failed) or invalid
(an API rejected it). Only active credentials are handed to a run; anything else makes the run
pause and ask the user to sign in again or update the key, with a signed link that works without
logging in to Atlas (it expires, and only identifies the user and app).
"""
from __future__ import annotations

import builtins
import time
from typing import Any

import httpx
import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.logging import get_logger
from atlas.core.security import Cipher, mask
from atlas.infra.adapters.base import UserVault
from atlas.infra.db.repositories import ConnectionRepo, OAuthStateRepo
from atlas.services.oauth import OAuthError, OAuthService, Tokens

log = get_logger("atlas.connections")
REFRESH_MARGIN_S = 120          # refresh OAuth tokens this long before they expire
EXPIRING_SOON_S = 3 * 24 * 3600


class ConnectionService:
    def __init__(self, cipher: Cipher, *, settings: Settings | None = None, oauth: OAuthService | None = None,
                 nango_url: str = "", nango_secret: str = "", http: httpx.AsyncClient | None = None) -> None:
        self.cipher, self.settings, self.oauth = cipher, settings, oauth
        self.nango_url, self.nango_secret = nango_url.rstrip("/"), nango_secret
        self.http = http or httpx.AsyncClient(timeout=20)

    # ================================================================ storing
    async def save(self, s: AsyncSession, user_id: str, auth_ref: str, *, kind: str, secret: str, label: str = "",
                   expires_at: float | None = None, refresh_token: str = "", scopes: str = "") -> None:
        """Store a credential for an app, encrypted, and mark it active."""
        await ConnectionRepo(s, user_id).upsert(
            auth_ref, kind=kind, secret_enc=self.cipher.encrypt(secret), label=label[:100], expires_at=expires_at,
            refresh_enc=self.cipher.encrypt(refresh_token) if refresh_token else "", scopes=scopes,
            status="active", last_error="", external_id="", updated_at=time.time())

    async def save_oauth(self, s: AsyncSession, user_id: str, auth_ref: str, tokens: Tokens) -> None:
        """Store the tokens a sign-in returned (access, refresh, expiry, scopes)."""
        await self.save(s, user_id, auth_ref, kind="oauth2", secret=tokens.access_token, expires_at=tokens.expires_at,
                        refresh_token=tokens.refresh_token, scopes=tokens.scopes)

    async def add_token(self, s: AsyncSession, user_id: str, auth_ref: str, token: str) -> None:
        """Store a token the person pasted."""
        await self.save(s, user_id, auth_ref, kind="token", secret=token)

    async def add_nango(self, s: AsyncSession, user_id: str, auth_ref: str, connection_id: str) -> None:
        """Record an app connected through Nango (Nango holds the credential)."""
        await ConnectionRepo(s, user_id).upsert(auth_ref, kind="nango", external_id=connection_id, secret_enc="",
                                                status="active", updated_at=time.time())

    async def remove(self, s: AsyncSession, user_id: str, auth_ref: str) -> None:
        """Delete an app's credential."""
        await ConnectionRepo(s, user_id).delete(auth_ref)

    async def forget(self, s: AsyncSession, user_id: str, auth_ref: str) -> bool:
        """Remove a sign-in, and first tell the service it's no longer used, where it says how: deleting Atlas's copy
        alone leaves the tokens working until they expire. Returns whether the service confirmed."""
        row = await ConnectionRepo(s, user_id).get(auth_ref)
        told = False
        if row is not None and row.kind == "oauth2" and self.oauth is not None:
            refresh = self.cipher.decrypt(row.refresh_enc) if row.refresh_enc else ""
            access = self.cipher.decrypt(row.secret_enc) if row.secret_enc else ""
            # ending the refresh token ends the sign-in (and, for most services, its access tokens with it)
            told = await self.oauth.revoke(s, auth_ref, refresh, "refresh_token") if refresh else False
            told = await self.oauth.revoke(s, auth_ref, access, "access_token") or told
        await self.remove(s, user_id, auth_ref)
        return told

    async def mark(self, s: AsyncSession, user_id: str, auth_ref: str, status: str, error: str = "") -> None:
        """Record a credential's status (expired, invalid…) and the error that showed it."""
        row = await ConnectionRepo(s, user_id).get(auth_ref)
        if row is not None:
            row.status, row.last_error, row.updated_at = status, error[:500], time.time()

    # ================================================================ listing
    @staticmethod
    def _status(row: Any, now: float) -> str:
        if row.status != "active":
            return str(row.status)
        if row.expires_at and row.expires_at <= now and not (row.kind == "oauth2" and row.refresh_enc):
            return "expired"
        if row.expires_at and row.expires_at - now < EXPIRING_SOON_S and row.kind in ("api_key", "token"):
            return "expiring"
        return "active"

    async def list(self, s: AsyncSession, user_id: str) -> list[dict[str, Any]]:
        """This person's credentials as the app shows them: kind, status, expiry and a masked hint, never the secret."""
        now = time.time()
        out = []
        for c in await ConnectionRepo(s, user_id).list():
            secret = self.cipher.decrypt(c.secret_enc) if c.secret_enc else ""
            out.append({"auth_ref": c.auth_ref, "kind": c.kind, "label": c.label, "status": self._status(c, now),
                        "hint": mask(secret) if secret else "", "expires_at": c.expires_at, "scopes": c.scopes,
                        "renews_automatically": c.kind in ("oauth2", "nango") and bool(c.refresh_enc or c.kind == "nango"),
                        "last_used_at": c.last_used_at, "last_error": c.last_error,
                        "created_at": c.created_at, "updated_at": c.updated_at})
        return out

    # ================================================================ connect links
    @staticmethod
    async def finished_sign_in(s: AsyncSession, state: str) -> str:
        """The app a sign-in already finished for (its auth_ref), when its link is opened again; "" otherwise. A
        sign-in link works once, so the second visit is refused, but it shouldn't read as a failure."""
        started = await OAuthStateRepo.peek(s, state)
        if started is None or not started.used:
            return ""
        row = await ConnectionRepo(s, started.user_id).get(started.auth_ref)
        return started.auth_ref if row is not None and row.status == "active" else ""

    def link(self, user_id: str, auth_ref: str) -> str:
        """A link the user can open in any browser to sign in or paste a key for this app."""
        st = self._settings()
        token = jwt.encode({"sub": user_id, "app": auth_ref, "aud": "atlas-connect",
                            "exp": int(time.time() + st.connect_link_ttl_s)}, st.secret_key, algorithm="HS256")
        return f"{st.public_base_url.rstrip('/')}/v1/connect/{auth_ref}?t={token}"

    def verify_link(self, token: str, auth_ref: str) -> str:
        """Check a connect link's signed token; the person it's for. Raises PermissionError for an expired or forged link."""
        st = self._settings()
        try:
            claims = jwt.decode(token, st.secret_key, algorithms=["HS256"], audience="atlas-connect")
        except jwt.PyJWTError as e:
            raise PermissionError("this link has expired or isn't valid; ask Atlas for a new one") from e
        if claims.get("app") != auth_ref:
            raise PermissionError("this link is for a different app")
        return str(claims["sub"])

    def _settings(self) -> Settings:
        if self.settings is None:
            raise RuntimeError("ConnectionService needs settings for connect links")
        return self.settings

    # ================================================================ per-run vault
    async def vault(self, s: AsyncSession, user_id: str) -> UserVault:
        """This person's credentials, decrypted, for one run (expired ones left out, Nango ones fetched)."""
        now = time.time()
        secrets: dict[str, str] = {}
        for c in await ConnectionRepo(s, user_id).list():
            if c.kind == "nango":
                if self.nango_url:
                    token = await self._nango_token(c.auth_ref, c.external_id)
                    if token:
                        secrets[c.auth_ref] = token
                continue
            if c.kind == "oauth2":
                stale = c.status != "active" or (c.expires_at is not None and c.expires_at - now < REFRESH_MARGIN_S)
                if stale and not await self._refresh(s, user_id, c):
                    continue
            elif c.status != "active" or (c.expires_at is not None and c.expires_at <= now):
                if c.status == "active":
                    c.status, c.last_error = "expired", "past the expiry date you set"
                continue
            if c.secret_enc:
                secrets[c.auth_ref] = self.cipher.decrypt(c.secret_enc)
        how = {ref: "oauth" for ref in (await self.oauth.ready_providers(s) if self.oauth else set())}
        return UserVault(user_id, secrets, how=how,
                         link=(lambda ref: self.link(user_id, ref)) if self.settings else None)

    async def _refresh(self, s: AsyncSession, user_id: str, c: Any) -> bool:
        if not (self.oauth and c.refresh_enc):
            c.status, c.last_error = "expired", "the sign-in expired and can't be renewed; sign in again"
            return False
        try:
            t = await self.oauth.refresh(s, c.auth_ref, self.cipher.decrypt(c.refresh_enc))
        except OAuthError as e:
            log.warning("refresh failed for %s/%s: %s", user_id, c.auth_ref, e)
            c.status, c.last_error = "expired", f"renewing the sign-in failed: {e}"
            return False
        c.secret_enc, c.expires_at = self.cipher.encrypt(t.access_token), t.expires_at
        c.refresh_enc = self.cipher.encrypt(t.refresh_token) if t.refresh_token else c.refresh_enc
        c.status, c.last_error, c.updated_at = "active", "", time.time()
        return True

    async def after_run(self, s: AsyncSession, user_id: str, vault: UserVault) -> builtins.list[str]:
        """Persist what the run learned: last use, and credentials an API rejected. Rejected OAuth
        credentials get one immediate refresh; returns the apps that work again (so the run can resume)."""
        repo = ConnectionRepo(s, user_id)
        recovered = []
        for ref, at in vault.used.items():
            row = await repo.get(ref)
            if row is not None:
                row.last_used_at = at
        wants = getattr(vault, "wants", {})
        for ref, more in wants.items():                      # the next sign-in asks for the extra access
            if self.oauth is not None:
                await self.oauth.add_scopes(s, ref, more)
        for ref, reason in vault.rejected.items():
            row = await repo.get(ref)
            if row is None:
                continue
            row.status, row.last_error, row.updated_at = "invalid", reason[:500], time.time()
            if row.kind == "oauth2" and ref not in wants and await self._refresh(s, user_id, row):
                recovered.append(ref)
        return recovered

    async def _nango_token(self, provider_config_key: str, connection_id: str) -> str | None:
        try:
            r = await self.http.get(f"{self.nango_url}/connection/{connection_id}",
                                    params={"provider_config_key": provider_config_key},
                                    headers={"Authorization": f"Bearer {self.nango_secret}"})
            r.raise_for_status()
            creds = r.json().get("credentials", {})
            return creds.get("access_token") or creds.get("apiKey") or creds.get("api_key")
        except (httpx.HTTPError, ValueError) as e:
            log.warning("nango token fetch failed for %s: %s", provider_config_key, e)
            return None

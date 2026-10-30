"""App connections (the user's own Gmail, Notion… credentials).

Two kinds: `token` (the user pastes a token/API key; stored encrypted) and `nango`
(Nango holds and refreshes the OAuth token; we store only the connection id and fetch a
fresh access token when a run starts).
"""
from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.logging import get_logger
from atlas.core.security import Cipher
from atlas.infra.adapters.base import UserVault
from atlas.infra.db.repositories import ConnectionRepo

log = get_logger("atlas.connections")


class ConnectionService:
    def __init__(self, cipher: Cipher, *, nango_url: str = "", nango_secret: str = "",
                 http: httpx.AsyncClient | None = None) -> None:
        self.cipher = cipher
        self.nango_url, self.nango_secret = nango_url.rstrip("/"), nango_secret
        self.http = http or httpx.AsyncClient(timeout=20)

    async def add_token(self, s: AsyncSession, user_id: str, auth_ref: str, token: str) -> None:
        await ConnectionRepo(s, user_id).upsert(auth_ref, kind="token", secret_enc=self.cipher.encrypt(token))

    async def add_nango(self, s: AsyncSession, user_id: str, auth_ref: str, connection_id: str) -> None:
        await ConnectionRepo(s, user_id).upsert(auth_ref, kind="nango", external_id=connection_id, secret_enc="")

    async def list(self, s: AsyncSession, user_id: str) -> list[dict[str, Any]]:
        return [{"auth_ref": c.auth_ref, "kind": c.kind, "created_at": c.created_at}
                for c in await ConnectionRepo(s, user_id).list()]

    async def remove(self, s: AsyncSession, user_id: str, auth_ref: str) -> None:
        await ConnectionRepo(s, user_id).delete(auth_ref)

    async def vault(self, s: AsyncSession, user_id: str) -> UserVault:
        secrets: dict[str, str] = {}
        for c in await ConnectionRepo(s, user_id).list():
            if c.kind == "token" and c.secret_enc:
                secrets[c.auth_ref] = self.cipher.decrypt(c.secret_enc)
            elif c.kind == "nango" and self.nango_url:
                token = await self._nango_token(c.auth_ref, c.external_id)
                if token:
                    secrets[c.auth_ref] = token
        return UserVault(user_id, secrets)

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

"""Adapter interface + the per-user credential vault adapters read from."""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from atlas.domain.models import Principal, ToolCard, ToolResult


class NotConnected(Exception):
    """The user hasn't connected the app this tool needs (or its credential stopped working).
    Carries a link the user can open to sign in or paste a key."""

    def __init__(self, auth_ref: str, connect_url: str, reason: str = "not connected", how: str = "token"):
        super().__init__(f"{auth_ref}: {reason}")
        self.auth_ref, self.connect_url, self.reason, self.how = auth_ref, connect_url, reason, how


class Vault(Protocol):
    """One user's credentials. Tokens never reach the model."""

    def is_connected(self, user_id: str, auth_ref: str) -> bool: ...
    def auth_headers(self, user_id: str, auth_ref: str) -> dict[str, str]: ...
    def secret(self, user_id: str, auth_ref: str) -> str: ...
    def connect_url(self, user_id: str, auth_ref: str) -> str: ...
    def how_to_connect(self, auth_ref: str) -> str: ...
    def reject(self, auth_ref: str, reason: str) -> None: ...
    def want_more(self, auth_ref: str, scopes: str) -> None: ...


class UserVault:
    """Snapshot of one user's working credentials, loaded per run (see services/connections.py).

    `how` says how each app is connected when it's missing: "oauth" (sign in), "api_key"
    (paste a key) or "token". `link` makes a signed connect link. Credentials an API rejects
    mid-run are recorded in `rejected`, so the run can persist that and ask to reconnect."""

    def __init__(self, user_id: str, secrets: dict[str, str], connect_base: str = "/v1/connections",
                 how: dict[str, str] | None = None, link: Callable[[str], str] | None = None) -> None:
        self.user_id = user_id
        self._secrets = dict(secrets)
        self.connect_base = connect_base
        self._how = how or {}
        self._link = link
        self.rejected: dict[str, str] = {}
        self.used: dict[str, float] = {}
        self.wants: dict[str, str] = {}          # access a service asked for that the sign-in doesn't have

    def _check(self, user_id: str) -> None:
        if user_id != self.user_id:
            raise PermissionError("vault belongs to another user")

    def is_connected(self, user_id: str, auth_ref: str) -> bool:
        self._check(user_id)
        return auth_ref in self._secrets

    def auth_headers(self, user_id: str, auth_ref: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.secret(user_id, auth_ref)}"}

    def secret(self, user_id: str, auth_ref: str) -> str:
        """The raw token or API key, for adapters that place it themselves (custom header, query)."""
        self._check(user_id)
        if auth_ref not in self._secrets:
            reason = self.rejected.get(auth_ref, "not connected")
            raise NotConnected(auth_ref, self.connect_url(user_id, auth_ref), reason, self.how_to_connect(auth_ref))
        self.used[auth_ref] = time.time()
        return self._secrets[auth_ref]

    def connect_url(self, user_id: str, auth_ref: str) -> str:
        self._check(user_id)
        return self._link(auth_ref) if self._link else f"{self.connect_base}/{auth_ref}"

    def how_to_connect(self, auth_ref: str) -> str:
        return self._how.get(auth_ref, "token")

    def reject(self, auth_ref: str, reason: str) -> None:
        """The API refused this credential (401): stop using it for the rest of the run."""
        self._secrets.pop(auth_ref, None)
        self.rejected[auth_ref] = reason

    def want_more(self, auth_ref: str, scopes: str) -> None:
        """The service said the sign-in works but needs more access (insufficient_scope): the next sign-in asks for
        it. Renewing the token wouldn't help, since a renewed token has the same access."""
        self.wants[auth_ref] = " ".join(dict.fromkeys((self.wants.get(auth_ref, "") + " " + scopes).split()))


@dataclass
class CallContext:
    principal: Principal
    vault: Vault
    extra: dict[str, Any] = field(default_factory=dict)


class Adapter(Protocol):
    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult: ...

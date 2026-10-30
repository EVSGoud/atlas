"""Adapter interface + the per-user credential vault adapters read from."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from atlas.domain.models import Principal, ToolCard, ToolResult


class NotConnected(Exception):
    """The user hasn't connected the app this tool needs. Carries a connect link."""

    def __init__(self, auth_ref: str, connect_url: str):
        super().__init__(f"{auth_ref} not connected")
        self.auth_ref = auth_ref
        self.connect_url = connect_url


class Vault(Protocol):
    """One user's credentials. Tokens never reach the model."""

    def is_connected(self, user_id: str, auth_ref: str) -> bool: ...
    def auth_headers(self, user_id: str, auth_ref: str) -> dict[str, str]: ...
    def connect_url(self, user_id: str, auth_ref: str) -> str: ...


class UserVault:
    """Snapshot of one user's connections, loaded per request (see services/connections.py)."""

    def __init__(self, user_id: str, secrets: dict[str, str], connect_base: str = "/v1/connections") -> None:
        self.user_id = user_id
        self._secrets = secrets
        self.connect_base = connect_base

    def _check(self, user_id: str) -> None:
        if user_id != self.user_id:
            raise PermissionError("vault belongs to another user")

    def is_connected(self, user_id: str, auth_ref: str) -> bool:
        self._check(user_id)
        return auth_ref in self._secrets

    def auth_headers(self, user_id: str, auth_ref: str) -> dict[str, str]:
        self._check(user_id)
        if auth_ref not in self._secrets:
            raise NotConnected(auth_ref, self.connect_url(user_id, auth_ref))
        return {"Authorization": f"Bearer {self._secrets[auth_ref]}"}

    def connect_url(self, user_id: str, auth_ref: str) -> str:
        return f"{self.connect_base}/{auth_ref}"


@dataclass
class CallContext:
    principal: Principal
    vault: Vault
    extra: dict[str, Any] = field(default_factory=dict)


class Adapter(Protocol):
    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult: ...

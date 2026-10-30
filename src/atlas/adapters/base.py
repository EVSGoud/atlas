"""Adapter interface + the credential vault interface adapters use."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from atlas.models import Principal, ToolCard, ToolResult


class NotConnected(Exception):
    """The user hasn't connected the app this tool needs. Carries a connect link."""

    def __init__(self, auth_ref: str, connect_url: str):
        super().__init__(f"{auth_ref} not connected")
        self.auth_ref = auth_ref
        self.connect_url = connect_url


class Vault(Protocol):
    """Holds per-user credentials (Nango in production). Tokens never reach the model."""

    def is_connected(self, user_id: str, auth_ref: str) -> bool: ...
    def auth_headers(self, user_id: str, auth_ref: str) -> dict[str, str]: ...
    def connect_url(self, user_id: str, auth_ref: str) -> str: ...


class InMemoryVault:
    def __init__(self) -> None:
        self._tokens: dict[tuple[str, str], str] = {}

    def connect(self, user_id: str, auth_ref: str, token: str) -> None:
        self._tokens[(user_id, auth_ref)] = token

    def is_connected(self, user_id: str, auth_ref: str) -> bool:
        return (user_id, auth_ref) in self._tokens

    def auth_headers(self, user_id: str, auth_ref: str) -> dict[str, str]:
        if not self.is_connected(user_id, auth_ref):
            raise NotConnected(auth_ref, self.connect_url(user_id, auth_ref))
        return {"Authorization": f"Bearer {self._tokens[(user_id, auth_ref)]}"}

    def connect_url(self, user_id: str, auth_ref: str) -> str:
        return f"https://connect.example/{auth_ref}?user={user_id}"


@dataclass
class CallContext:
    principal: Principal
    vault: Vault
    extra: dict[str, Any] = field(default_factory=dict)


class Adapter(Protocol):
    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult: ...

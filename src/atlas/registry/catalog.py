"""Per-user tool catalog: the single source of truth for what tools exist and how to call them."""
from __future__ import annotations

import re
from typing import Any, Awaitable, Callable

from atlas.models import Binding, Risk, SagaSpec, ToolCard

NativeFn = Callable[..., Awaitable[Any]]

_NAME_RE = re.compile(r"^[a-z0-9_]+__[a-z0-9_]+$")


def namespaced(app: str, tool: str) -> str:
    clean = lambda s: re.sub(r"[^a-z0-9_]", "_", s.lower()).strip("_")
    return f"{clean(app)}__{clean(tool)}"


class Catalog:
    def __init__(self) -> None:
        self._cards: dict[str, ToolCard] = {}          # key: f"{owner}:{name}"
        self._natives: dict[str, NativeFn] = {}
        self._listeners: list[Callable[[ToolCard], None]] = []

    # ---- registration ----
    def on_change(self, fn: Callable[[ToolCard], None]) -> None:
        self._listeners.append(fn)

    def add(self, card: ToolCard) -> ToolCard:
        if not _NAME_RE.match(card.name):
            raise ValueError(f"tool name must be app__tool, got {card.name!r}")
        self._cards[f"{card.owner}:{card.name}"] = card
        for fn in self._listeners:
            fn(card)
        return card

    def remove(self, owner: str, name: str) -> None:
        self._cards.pop(f"{owner}:{name}", None)

    def native(
        self, app: str, name: str, description: str, *,
        risk: Risk = Risk.READ, capabilities: list[str] | None = None,
        example_queries: list[str] | None = None, input_schema: dict | None = None,
        saga: SagaSpec | None = None, postconditions: list[str] | None = None,
        expected_output: dict | None = None, auth_ref: str | None = None,
        idempotent: bool = False, owner: str = "system",
    ) -> Callable[[NativeFn], NativeFn]:
        """Decorator registering a Python coroutine as a tool."""
        def deco(fn: NativeFn) -> NativeFn:
            full = namespaced(app, name)
            self._natives[full] = fn
            self.add(ToolCard(
                name=full, app=app, description=description, risk=risk, owner=owner,
                capabilities=capabilities or [], example_queries=example_queries or [],
                input_schema=input_schema or {"type": "object", "properties": {}},
                binding=Binding(
                    kind="native", function=full, saga=saga or SagaSpec(),
                    postconditions=postconditions or [], expected_output=expected_output,
                    auth_ref=auth_ref, idempotent=idempotent,
                ),
            ))
            return fn
        return deco

    def native_fn(self, function: str) -> NativeFn:
        return self._natives[function]

    # ---- lookup ----
    def get(self, user_id: str, name: str) -> ToolCard | None:
        return self._cards.get(f"{user_id}:{name}") or self._cards.get(f"system:{name}")

    def visible_to(self, user_id: str) -> list[ToolCard]:
        return [c for c in self._cards.values()
                if c.enabled and c.owner in ("system", user_id)]

    def all(self) -> list[ToolCard]:
        return list(self._cards.values())

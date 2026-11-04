"""Native tools: Python coroutines shipped with the server (or a plugin). Their cards are
synced into the database as system tools at startup; the functions stay in-process."""
from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable
from typing import Any

from atlas.domain.models import Binding, Risk, SagaSpec, ToolCard, ToolResult
from atlas.infra.adapters.base import CallContext

NativeFn = Callable[..., Awaitable[Any]]


def namespaced(app: str, tool: str) -> str:
    def clean(s: str) -> str:
        return re.sub(r"[^a-z0-9_]", "_", s.lower()).strip("_")
    return f"{clean(app)}__{clean(tool)}"


class ToolError(Exception):
    """Raise from a native tool to signal a typed failure (status like HTTP)."""

    def __init__(self, message: str, status: int = 500):
        super().__init__(message)
        self.status = status


class NativeRegistry:
    def __init__(self) -> None:
        self.functions: dict[str, NativeFn] = {}
        self.cards: dict[str, ToolCard] = {}

    def tool(
        self, app: str, name: str, description: str, *,
        risk: Risk = Risk.READ, capabilities: list[str] | None = None,
        example_queries: list[str] | None = None, input_schema: dict[str, Any] | None = None,
        saga: SagaSpec | None = None, postconditions: list[str] | None = None,
        expected_output: dict[str, Any] | None = None, auth_ref: str | None = None,
        idempotent: bool = False, tags: list[str] | None = None, egress: bool = False,
    ) -> Callable[[NativeFn], NativeFn]:
        def deco(fn: NativeFn) -> NativeFn:
            full = namespaced(app, name)
            self.functions[full] = fn
            self.cards[full] = ToolCard(
                name=full, app=app, description=description, risk=risk, source="native",
                capabilities=capabilities or [], example_queries=example_queries or [], tags=tags or [],
                input_schema=input_schema or _schema_from_signature(fn),
                binding=Binding(kind="native", function=full, saga=saga or SagaSpec(),
                                postconditions=postconditions or [], expected_output=expected_output,
                                auth_ref=auth_ref, idempotent=idempotent, egress=egress))
            return fn
        return deco


def _schema_from_signature(fn: NativeFn) -> dict[str, Any]:
    props: dict[str, Any] = {}
    required = []
    for p in inspect.signature(fn).parameters.values():
        if p.name.startswith("_") or p.kind in (p.VAR_KEYWORD, p.VAR_POSITIONAL):
            continue
        ann = p.annotation if isinstance(p.annotation, str) else getattr(p.annotation, "__name__", "")
        base = str(ann).split("[")[0].split("|")[0].strip()
        t = {"int": "integer", "float": "number", "bool": "boolean", "list": "array", "dict": "object",
             "str": "string"}.get(base)
        # unannotated or Any: say nothing rather than claim "string" (arguments are type-checked)
        props[p.name] = {"type": t} if t else {}
        if p.default is p.empty:
            required.append(p.name)
    return {"type": "object", "properties": props, "required": required}


class NativeAdapter:
    def __init__(self, registry: NativeRegistry) -> None:
        self.registry = registry

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult:
        fn = self.registry.functions.get(card.binding.function or card.name)
        if fn is None:
            return ToolResult(ok=False, error="native function not loaded", status=500)
        try:
            if "_ctx" in inspect.signature(fn).parameters:
                data = await fn(**args, _ctx=ctx)
            else:
                data = await fn(**args)
            return ToolResult(ok=True, data=data, status=200)   # all tool output is untrusted by default
        except ToolError as e:
            return ToolResult(ok=False, error=str(e), status=e.status)
        except TypeError as e:                                   # bad arguments from the model
            return ToolResult(ok=False, error=f"bad arguments: {e}", status=400)

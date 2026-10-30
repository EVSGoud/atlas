from __future__ import annotations

from typing import Any

from atlas.adapters.base import CallContext
from atlas.models import ToolCard, ToolResult
from atlas.registry.catalog import Catalog


class ToolError(Exception):
    """Raise from a native tool to signal a typed failure (status like HTTP)."""

    def __init__(self, message: str, status: int = 500):
        super().__init__(message)
        self.status = status


class NativeAdapter:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult:
        fn = self.catalog.native_fn(card.binding.function or card.name)
        try:
            data = await fn(**args, _ctx=ctx) if _accepts_ctx(fn) else await fn(**args)
            return ToolResult(ok=True, data=data, status=200)  # all tool output is untrusted by default
        except ToolError as e:
            return ToolResult(ok=False, error=str(e), status=e.status)


def _accepts_ctx(fn) -> bool:
    import inspect
    return "_ctx" in inspect.signature(fn).parameters

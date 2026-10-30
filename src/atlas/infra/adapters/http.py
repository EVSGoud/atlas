"""Calls a REST endpoint described by the tool's Binding.

Egress control: the URL comes only from the binding (set at registration time),
never from the model's arguments.
"""
from __future__ import annotations

from typing import Any

import httpx

from atlas.domain.models import ToolCard, ToolResult
from atlas.infra.adapters.base import CallContext


class HttpAdapter:
    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.client = client or httpx.AsyncClient()

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult:
        b = card.binding
        if not b.endpoint:
            return ToolResult(ok=False, error="binding has no endpoint", status=500)
        headers = ctx.vault.auth_headers(ctx.principal.user_id, b.auth_ref) if b.auth_ref else {}
        url = b.endpoint
        kwargs: dict[str, Any] = {"headers": headers, "timeout": b.timeout_s}
        if b.arg_placement == "path":
            from urllib.parse import quote
            path_keys = {k for k in args if "{" + k + "}" in url}
            url = url.format(**{k: quote(str(args[k]), safe="") for k in path_keys})
            rest = {k: v for k, v in args.items() if k not in path_keys}
            if rest:
                kwargs["params"] = rest
        elif b.arg_placement == "query":
            kwargs["params"] = args
        else:
            kwargs["json"] = args
        try:
            r = await self.client.request(b.method, url, **kwargs)
        except httpx.TimeoutException:
            return ToolResult(ok=False, error="timeout", status=504)
        except httpx.HTTPError as e:
            return ToolResult(ok=False, error=f"network: {e}", status=503)
        try:
            data = r.json()
        except ValueError:
            data = r.text
        if r.status_code >= 400:
            return ToolResult(ok=False, error=str(data)[:500], status=r.status_code)
        return ToolResult(ok=True, data=data, status=r.status_code)

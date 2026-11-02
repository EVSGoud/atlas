"""Calls a REST endpoint described by the tool's Binding.

Egress control: the URL comes only from the binding (set at registration time),
never from the model's arguments; path arguments are URL-encoded into it.

Placement modes: all arguments in the body, the query string or the path template, or
"sections" (imported catalogs such as ACI), where each argument has its own section
(path / query / header / body) and hidden parameters carry fixed values.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from atlas.domain.models import Binding, ToolCard, ToolResult
from atlas.infra.adapters.base import CallContext


def build_request(b: Binding, args: dict[str, Any], secret: str | None) -> dict[str, Any]:
    """Method, URL and httpx keyword arguments for one call. Pure, so it can be tested directly."""
    url = b.endpoint or ""
    kw: dict[str, Any] = {"headers": {}}
    if b.arg_placement == "sections":
        parts: dict[str, dict[str, Any]] = {s: dict(v) for s, v in b.fixed_args.items()}
        for k, v in args.items():
            parts.setdefault(b.arg_sections.get(k, "body"), {})[k] = v
        path = parts.pop("path", {})
        url = url.format(**{k: quote(str(v), safe="") for k, v in path.items()})
        kw["headers"].update({k: str(v) for k, v in parts.pop("header", {}).items()})
        if parts.get("query"):
            kw["params"] = parts["query"]
        if parts.get("body"):
            kw["json"] = parts["body"]
    elif b.arg_placement == "path":
        path_keys = {k for k in args if "{" + k + "}" in url}
        url = url.format(**{k: quote(str(args[k]), safe="") for k in path_keys})
        rest = {k: v for k, v in args.items() if k not in path_keys}
        if rest:
            kw["params"] = rest
    elif b.arg_placement == "query":
        kw["params"] = args
    else:
        kw["json"] = args
    if secret is not None:
        scheme = b.auth_scheme or {"type": "oauth2", "location": "header", "name": "Authorization", "prefix": "Bearer"}
        value = f"{scheme['prefix']} {secret}" if scheme.get("prefix") else secret
        name = scheme.get("name") or "Authorization"
        if scheme.get("location") == "query":
            kw.setdefault("params", {})[name] = value
        else:
            kw["headers"][name] = value
    return {"method": b.method, "url": url, **kw}


class HttpAdapter:
    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.client = client or httpx.AsyncClient(follow_redirects=True)

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult:
        b = card.binding
        if not b.endpoint:
            return ToolResult(ok=False, error="binding has no endpoint", status=500)
        secret = ctx.vault.secret(ctx.principal.user_id, b.auth_ref) if b.auth_ref else None
        try:
            req = build_request(b, args, secret)
            r = await self.client.request(req.pop("method"), req.pop("url"), timeout=b.timeout_s, **req)
        except httpx.TimeoutException:
            return ToolResult(ok=False, error="timeout", status=504)
        except httpx.HTTPError as e:
            return ToolResult(ok=False, error=f"network: {e}", status=503)
        except (KeyError, IndexError, ValueError) as e:            # a path argument the model left out
            return ToolResult(ok=False, error=f"bad arguments: {e}", status=400)
        try:
            data = r.json()
        except ValueError:
            data = r.text
        if r.status_code >= 400:
            return ToolResult(ok=False, error=str(data)[:500], status=r.status_code)
        return ToolResult(ok=True, data=data, status=r.status_code)

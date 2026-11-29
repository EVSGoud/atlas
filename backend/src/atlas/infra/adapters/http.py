"""Calls a REST endpoint described by the tool's Binding.

Egress control: the URL comes only from the binding (set at registration time),
never from the model's arguments; path arguments are URL-encoded into it.

Placement modes: all arguments in the body, the query string or the path template, or
"sections" (imported catalogs such as ACI), where each argument has its own section
(path / query / header / body) and hidden parameters carry fixed values.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import quote

import httpx

from atlas.core.errors import BadRequest
from atlas.core.security import check_outbound_url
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


MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5_000_000


class HttpAdapter:
    """Every request, and every redirect it's sent on, is checked against the outbound rules at the moment it's made:
    an address that was public when the tool was registered can point somewhere private later, or redirect there.
    A credential is never carried to another host, and an answer bigger than MAX_RESPONSE_BYTES is refused."""

    def __init__(self, client: httpx.AsyncClient | None = None, *, allow_private: bool = True) -> None:
        self.client = client or httpx.AsyncClient()
        self.allow_private = allow_private

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult:
        """Call a REST endpoint as the tool's binding describes it: each argument in its place (path, query, header,
        body), the person's credential, the address checked at every request and redirect, and the answer capped in
        size."""
        b = card.binding
        if not b.endpoint:
            return ToolResult(ok=False, error="binding has no endpoint", status=500)
        secret = ctx.vault.secret(ctx.principal.user_id, b.auth_ref) if b.auth_ref else None
        try:
            req = build_request(b, args, secret)
            status, body = await self._send(req.pop("method"), req.pop("url"), b.timeout_s, secret, req)
        except httpx.TimeoutException:
            return ToolResult(ok=False, error="timeout", status=504)
        except httpx.HTTPError as e:
            return ToolResult(ok=False, error=f"network: {e}", status=503)
        except Refused as e:
            return ToolResult(ok=False, error=str(e), status=e.status)
        except (KeyError, IndexError, ValueError) as e:            # a path argument the model left out
            return ToolResult(ok=False, error=f"bad arguments: {e}", status=400)
        text = body.decode("utf-8", errors="replace")
        try:
            data = json.loads(text)
        except ValueError:
            data = text
        if status >= 400:
            return ToolResult(ok=False, error=str(data)[:500], status=status)
        return ToolResult(ok=True, data=data, status=status)

    async def _send(self, method: str, url: str, seconds: float, secret: str | None,
                    kw: dict[str, Any]) -> tuple[int, bytes]:
        first = httpx.URL(url).host
        for _ in range(MAX_REDIRECTS + 1):
            try:
                await asyncio.to_thread(check_outbound_url, url, allow_private=self.allow_private)
            except BadRequest as e:
                raise Refused(f"blocked address {httpx.URL(url).host}: {e}", 403) from e
            r = await self.client.send(self.client.build_request(method, url, timeout=seconds, **kw), stream=True)
            try:
                if r.is_redirect and r.headers.get("location"):
                    url = str(r.url.join(r.headers["location"]))
                    if r.status_code not in (307, 308):                # the body only follows a 307 or 308
                        method, kw = "GET", {"headers": kw.get("headers", {})}
                    kw = {k: v for k, v in kw.items() if k != "params"}  # the new address carries its own query
                    if httpx.URL(url).host != first and secret:       # never hand the credential to another host
                        kw["headers"] = {k: v for k, v in kw.get("headers", {}).items() if secret not in str(v)}
                    continue
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise Refused(f"the answer is bigger than {MAX_RESPONSE_BYTES // 1_000_000} MB", 502)
                return r.status_code, bytes(body)
            finally:
                await r.aclose()
        raise Refused(f"more than {MAX_REDIRECTS} redirects", 508)


class Refused(Exception):
    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status

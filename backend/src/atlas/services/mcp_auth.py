"""Sign-in for MCP servers: the MCP authorization spec (OAuth 2.1 with discovery), using the MCP SDK's helpers.

A server that wants sign-in answers 401, with a WWW-Authenticate header that points to its metadata. From there:
  1. protected-resource metadata (RFC 9728): which sign-in service the server trusts, and its canonical address
  2. that service's metadata (RFC 8414, or OpenID discovery): where to send the person and where to get tokens
  3. dynamic client registration (RFC 7591): Atlas registers itself, with its own callback address
What comes out is stored as an ordinary sign-in provider named mcp-<server id>, one per server a person adds, so the
sign-in page, the callback, the encrypted tokens, their renewal and runs pausing to "connect" work as for any app.
The server's address goes with every authorize and token request (RFC 8707 `resource`), so a token it hands out is
only good for that server.

Every address the metadata names is checked like any user-supplied URL before Atlas calls it: a server can't use its
metadata to point Atlas at the local network. Redirects aren't followed.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from atlas.core.errors import BadRequest
from atlas.core.security import check_outbound_url

GRANTS = ["authorization_code", "refresh_token"]


def provider_ref(server_id: str) -> str:
    """The name an MCP server's sign-in is stored under (mcp-<server id>)."""
    return f"mcp-{server_id}"


@dataclass
class SignInSetup:
    authorize_url: str
    token_url: str
    client_id: str
    client_secret: str
    scopes: str
    resource: str               # the server's canonical address, sent with every request for a token
    issuer: str
    revoke_url: str = ""        # where a sign-in is ended when the server is removed (RFC 7009), if it says


def host_of(url: str) -> str:
    """The host name in a URL, lower-cased."""
    return (urlparse(url).hostname or "").lower()


def same_site(a: str, b: str) -> bool:
    """mcp.notion.com and api.notion.com are one site; notion.example.net isn't. (Last two labels: a rough cut that
    errs towards a warning, e.g. for x.co.uk.)"""
    def site(u: str) -> str:
        return ".".join(host_of(u).split(".")[-2:])
    return bool(site(a)) and site(a) == site(b)


class SignInUnavailable(BadRequest):
    pass


async def discover(url: str, *, redirect_uri: str, allow_private: bool, http: Any = None,
                   client_name: str = "Atlas") -> SignInSetup:
    """Find out how to sign in to the MCP server at `url`, and register Atlas with its sign-in service."""
    import httpx2
    from mcp.client.auth.exceptions import OAuthRegistrationError
    from mcp.client.auth.utils import (
        build_oauth_authorization_server_metadata_discovery_urls,
        build_protected_resource_metadata_discovery_urls,
        create_client_registration_request,
        extract_resource_metadata_from_www_auth,
        extract_scope_from_www_auth,
        get_client_metadata_scopes,
        handle_auth_metadata_response,
        handle_protected_resource_response,
        handle_registration_response,
    )
    from mcp.shared.auth import OAuthClientMetadata
    from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url

    async def checked(u: str) -> str:
        await asyncio.to_thread(check_outbound_url, u, allow_private=allow_private)
        return u

    own = http is None
    http = http or httpx2.AsyncClient(timeout=20, follow_redirects=False)
    try:
        # the server's own answer to an unsigned request says where its metadata is (and, sometimes, which scopes)
        probe = await http.post(await checked(url), json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "atlas", "version": "1"}}},
            headers={"Accept": "application/json, text/event-stream"})
        if probe.status_code != 401:
            raise SignInUnavailable("this server didn't ask for sign-in, so there's nothing to sign in to")
        meta_url = extract_resource_metadata_from_www_auth(probe)
        asked_scope = extract_scope_from_www_auth(probe)

        prm = None
        for u in build_protected_resource_metadata_discovery_urls(meta_url, url):
            prm = await handle_protected_resource_response(await http.get(await checked(u)))
            if prm is not None:
                break
        resource = resource_url_from_server_url(url)
        if prm is not None and prm.resource and not check_resource_allowed(resource, str(prm.resource)):
            raise SignInUnavailable(f"the server's sign-in is for {prm.resource}, not for {url}")
        auth_server = str(prm.authorization_servers[0]) if prm is not None and prm.authorization_servers else None

        asm = None
        for u in build_oauth_authorization_server_metadata_discovery_urls(auth_server, url):
            keep_looking, asm = await handle_auth_metadata_response(await http.get(await checked(u)))
            if asm is not None or not keep_looking:
                break
        if asm is None:
            raise SignInUnavailable("couldn't find this server's sign-in service")
        methods = asm.code_challenge_methods_supported
        if methods is not None and "S256" not in methods:
            raise SignInUnavailable("this server's sign-in doesn't support the secure (PKCE S256) sign-in Atlas uses")
        authorize, token = str(asm.authorization_endpoint), str(asm.token_endpoint)
        await checked(token)
        if urlparse(authorize).scheme != "https" and not allow_private:
            raise SignInUnavailable("this server's sign-in page isn't https")

        scopes = get_client_metadata_scopes(asked_scope, prm, asm, GRANTS) or ""
        revoke = str(asm.revocation_endpoint or "")
        if revoke:
            try:
                await checked(revoke)
            except BadRequest:
                revoke = ""
        found = SignInSetup(authorize_url=authorize, token_url=token, client_id="", client_secret="", scopes=scopes,
                            resource=resource, issuer=str(asm.issuer), revoke_url=revoke)
        if not asm.registration_endpoint:
            return found        # Atlas has to be registered by hand (GitHub): everything else is known
        from pydantic import AnyUrl
        meta = OAuthClientMetadata(client_name=client_name, redirect_uris=[AnyUrl(redirect_uri)], grant_types=GRANTS,
                                   response_types=["code"], token_endpoint_auth_method="none", scope=scopes or None)
        req = create_client_registration_request(asm, meta, auth_server or url)
        await checked(str(req.url))
        try:
            client = await handle_registration_response(await http.send(req))
        except OAuthRegistrationError as e:
            raise SignInUnavailable(f"the server's sign-in service wouldn't register Atlas: {e}"[:300]) from e
        found.client_id, found.client_secret = client.client_id or "", client.client_secret or ""
        return found
    except httpx2.HTTPError as e:
        raise SignInUnavailable(f"couldn't reach the server's sign-in service: {type(e).__name__}") from e
    finally:
        if own:
            await http.aclose()

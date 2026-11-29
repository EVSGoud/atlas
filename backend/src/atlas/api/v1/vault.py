"""The user's vault (credentials per app) and the connect flow a paused run links to.

    GET    /v1/vault                       your credentials: kind, status, expiry, masked hint
    PUT    /v1/vault/{app}                 add or replace an API key / token (optional label, expiry)
    DELETE /v1/vault/{app}                 remove it
    POST   /v1/vault/{app}/link            a connect link (sign in, or paste a key) for a UI button
    GET    /v1/vault/providers             apps you can sign in to, and whether sign-in is set up
    PUT    /v1/vault/providers/{app}       admin: the OAuth client registered with that provider

No Atlas login needed (the signed link identifies the user and app, and expires):
    GET    /v1/connect/{app}?t=…           OAuth app -> provider's sign-in page; others -> a key form
    POST   /v1/connect/{app}               the key form's submit
    GET    /v1/oauth/callback              the provider sends the user back here

Saving a credential resumes every run of that user that was waiting for the app.
"""
from __future__ import annotations

import html
import time
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, container, scoped
from atlas.container import Container
from atlas.core.errors import BadRequest, Forbidden
from atlas.domain.models import Principal
from atlas.services.mcp_auth import host_of, same_site
from atlas.services.oauth import CLIENT_GONE, OAuthError

router = APIRouter(tags=["vault"])


class SecretBody(BaseModel):
    secret: str = Field(min_length=1, max_length=8000)
    kind: str = Field(default="api_key", pattern="^(api_key|token)$")
    label: str = Field(default="", max_length=100)
    expires_at: float | None = None            # unix seconds; None = doesn't expire


class ProviderBody(BaseModel):
    client_id: str = Field(min_length=1, max_length=300)
    client_secret: str = Field(default="", max_length=2000)
    authorize_url: str | None = None
    token_url: str | None = None
    refresh_url: str | None = None
    scopes: str | None = None
    display_name: str | None = None
    extra: dict[str, Any] | None = None


# ------------------------------------------------------------------ the user's vault
@router.get("/vault")
async def list_vault(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                     c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/vault: this person's credentials: kind, status, expiry and a masked hint."""
    return await c.connections.list(s, p.user_id)


@router.put("/vault/{app}")
async def put_secret(app: str, body: SecretBody, p: Principal = Depends(scoped("settings")),
                     s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, Any]:
    """PUT /v1/vault/{app}: add or replace an API key or token; runs waiting for that app carry on."""
    if body.expires_at is not None and body.expires_at <= time.time():
        raise BadRequest("expires_at is in the past")
    await c.connections.save(s, p.user_id, app, kind=body.kind, secret=body.secret.strip(), label=body.label,
                             expires_at=body.expires_at)
    await s.commit()
    await c.assistant.reindex_after_connect(p.user_id, app)
    resumed = await c.assistant.resume_after_connect(p.user_id, app)
    return {"app": app, "status": "active", "resumed_runs": resumed}


@router.delete("/vault/{app}", status_code=204)
async def delete_secret(app: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                        c: Container = Depends(container)) -> None:
    """DELETE /v1/vault/{app}: remove an app's credential."""
    await c.connections.remove(s, p.user_id, app)


@router.post("/vault/{app}/link")
async def connect_link(app: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                       c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/vault/{app}/link: a signed link to connect an app (sign in, or paste a key), for a button."""
    how = "oauth" if app in await c.oauth.ready_providers(s) else "api_key"
    return {"app": app, "how": how, "connect_url": c.connections.link(p.user_id, app)}


@router.get("/vault/providers")
async def list_providers(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                         c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/vault/providers: the apps an admin has set up sign-in for."""
    return await c.oauth.listed(s)


@router.put("/vault/providers/{app}")
async def put_provider(app: str, body: ProviderBody, p: Principal = Depends(scoped("settings")),
                       s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, Any]:
    """PUT /v1/vault/providers/{app}: an admin sets the OAuth client Atlas signs in to an app with."""
    if "admin" not in p.scopes:
        raise Forbidden("only admins can set up sign-in for an app")
    await c.oauth.configure(s, app, client_id=body.client_id, client_secret=body.client_secret,
                           **body.model_dump(exclude={"client_id", "client_secret"}))
    return {"app": app, "sign_in_ready": True}


# ------------------------------------------------------------------ the connect flow (no Atlas login)
def _page(title: str, body: str, ok: bool = True, status: int | None = None) -> HTMLResponse:
    color = "#1d7f5c" if ok else "#b3412e"
    return HTMLResponse(
        f"<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title><body style='font:16px system-ui;max-width:520px;margin:48px auto;"
        f"padding:0 16px;color:#17202a'><h1 style='font-size:22px;color:{color}'>{html.escape(title)}</h1>{body}</body>",
        status_code=status or (200 if ok else 400))


def _where_page(c: Container, provider: Any, go: str) -> HTMLResponse:
    """Before an MCP server's sign-in: the server chose where its sign-in page is, so the person sees that site first
    (a hostile server could name a look-alike of a real one)."""
    at, server = host_of(provider.authorize_url), str(provider.extra.get("resource") or "")
    warn = "" if same_site(provider.authorize_url, server) else (
        f"<p style='color:#b3412e'><b>This is a different site from the server</b> ({html.escape(host_of(server))}). "
        f"Only continue if you expected that.</p>")
    here = ("<p style='color:#5a6577'>Finish signing in in this browser on this computer: the sign-in comes back to "
            "Atlas here.</p>") if c.settings.mode == "local" else ""
    return _page(f"Sign in to {provider.display_name}", (
        f"<p>Atlas will send you to <b>{html.escape(at)}</b> to sign in. Check the address bar there before you "
        f"type a password.</p>{warn}{here}"
        f"<p><a href='{html.escape(go)}' style='display:inline-block;padding:8px 16px;background:#2f6fd6;color:#fff;"
        f"border-radius:6px;text-decoration:none'>Continue to {html.escape(at)}</a></p>"))


@router.get("/connect/{app}", response_model=None)
async def connect_start(app: str, t: str = Query(...), go: bool = False, s: AsyncSession = DB,
                        c: Container = Depends(container)) -> RedirectResponse | HTMLResponse:
    """GET /v1/connect/{app}: where a connect link leads: the app's sign-in page, or a form for a key."""
    try:
        user_id = c.connections.verify_link(t, app)
    except PermissionError as e:
        return _page("Link expired", f"<p>{html.escape(str(e))}</p>", ok=False)
    if app in await c.oauth.ready_providers(s):
        provider = await c.oauth.provider(s, app)
        if app.startswith("mcp-") and provider is not None and not go:
            return _where_page(c, provider, f"/v1/connect/{quote(app)}?{urlencode({'t': t, 'go': 'true'})}")
        return RedirectResponse(await c.oauth.begin(s, user_id, app), status_code=302)
    a = html.escape(app)
    return _page(f"Add your {a} API key", (
        f"<p>Atlas needs a key for <b>{a}</b> to continue. It's stored encrypted and only used for your requests.</p>"
        f"<form method='post' action='/v1/connect/{a}'><input type='hidden' name='t' value='{html.escape(t)}'>"
        f"<p><label>API key or token<br><input name='secret' type='password' required autocomplete='off' "
        f"style='width:100%;padding:8px'></label></p><p><label>Expires in (days, optional)<br>"
        f"<input name='expires_days' type='number' min='1' style='width:120px;padding:8px'></label></p>"
        f"<button style='padding:8px 16px'>Save and continue</button></form>"))


@router.post("/connect/{app}")
async def connect_submit(app: str, t: str = Form(...), secret: str = Form(...), expires_days: str = Form(""),
                         s: AsyncSession = DB, c: Container = Depends(container)) -> HTMLResponse:
    """POST /v1/connect/{app}: the key form's submit; runs waiting for that app carry on."""
    try:
        user_id = c.connections.verify_link(t, app)
    except PermissionError as e:
        return _page("Link expired", f"<p>{html.escape(str(e))}</p>", ok=False)
    days = float(expires_days) if expires_days.strip() else None
    await c.connections.save(s, user_id, app, kind="api_key", secret=secret.strip(),
                             expires_at=time.time() + days * 86400 if days else None)
    await s.commit()
    await c.assistant.reindex_after_connect(user_id, app)
    resumed = await c.assistant.resume_after_connect(user_id, app)
    return _page(f"{app} connected", f"<p>Saved. {'Your request is continuing' if resumed else 'You can close this tab'}.</p>")


@router.get("/oauth/callback")
async def oauth_callback(state: str = Query(""), code: str = Query(""), error: str = Query(""),
                         s: AsyncSession = DB, c: Container = Depends(container)) -> HTMLResponse:
    """GET /v1/oauth/callback: an app's sign-in sends the browser back here; the tokens are saved and waiting runs carry on."""
    if error or not code:
        if error in CLIENT_GONE:
            if await c.oauth.forget_registration(s, await c.oauth.started_by(s, state)):
                return _page("Sign-in failed", "<p>The sign-in service no longer knows Atlas. Press Sign in again: "
                                               "Atlas will register itself afresh.</p>", ok=False)
        return _page("Sign-in cancelled", f"<p>{html.escape(error or 'No code was returned.')}</p>", ok=False)
    try:
        user_id, app, tokens = await c.oauth.finish(s, state, code)
    except OAuthError as e:
        done = await c.connections.finished_sign_in(s, state)
        if done:                       # this link was already used, by this sign-in: it worked the first time
            provider = await c.oauth.provider(s, done)
            return _page(f"You're already signed in to {provider.display_name if provider else done}",
                         "<p>This sign-in link works once, and it already did. You can close this tab.</p>",
                         status=400)            # still refused: nothing is exchanged a second time
        again = e.code in CLIENT_GONE and await c.oauth.forget_registration(s, e.auth_ref)
        hint = " Press Sign in again: Atlas will register itself afresh." if again else ""
        return _page("Sign-in failed", f"<p>{html.escape(str(e))}{hint}</p>", ok=False)
    await c.connections.save_oauth(s, user_id, app, tokens)
    await s.commit()
    servers = await c.assistant.reindex_after_connect(user_id, app)
    resumed = await c.assistant.resume_after_connect(user_id, app)
    provider = await c.oauth.provider(s, app)
    name = provider.display_name if provider else app
    then = ("Atlas is reading its tools, then your request carries on. You can close this tab." if servers and resumed
            else "Your request is continuing." if resumed
            else "Atlas is reading its tools now; you can close this tab." if servers else "You can close this tab.")
    return _page(f"Signed in to {name}", f"<p>{then}</p>")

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

from fastapi import APIRouter, Depends, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import container, db, scoped
from atlas.container import Container
from atlas.core.errors import BadRequest, Forbidden
from atlas.domain.models import Principal
from atlas.infra.db.repositories import OAuthProviderRepo
from atlas.services.oauth import OAuthError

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
async def list_vault(p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db),
                     c: Container = Depends(container)) -> list[dict[str, Any]]:
    return await c.connections.list(s, p.user_id)


@router.put("/vault/{app}")
async def put_secret(app: str, body: SecretBody, p: Principal = Depends(scoped("settings")),
                     s: AsyncSession = Depends(db), c: Container = Depends(container)) -> dict[str, Any]:
    if body.expires_at is not None and body.expires_at <= time.time():
        raise BadRequest("expires_at is in the past")
    await c.connections.save(s, p.user_id, app, kind=body.kind, secret=body.secret.strip(), label=body.label,
                             expires_at=body.expires_at)
    await s.commit()
    resumed = await c.assistant.resume_after_connect(p.user_id, app)
    return {"app": app, "status": "active", "resumed_runs": resumed}


@router.delete("/vault/{app}", status_code=204)
async def delete_secret(app: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db),
                        c: Container = Depends(container)) -> None:
    await c.connections.remove(s, p.user_id, app)


@router.post("/vault/{app}/link")
async def connect_link(app: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db),
                       c: Container = Depends(container)) -> dict[str, Any]:
    how = "oauth" if app in await c.oauth.ready_providers(s) else "api_key"
    return {"app": app, "how": how, "connect_url": c.connections.link(p.user_id, app)}


@router.get("/vault/providers")
async def list_providers(p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db),
                         c: Container = Depends(container)) -> list[dict[str, Any]]:
    ready = await c.oauth.ready_providers(s)
    return [{"app": r.auth_ref, "name": r.display_name or r.auth_ref, "scopes": r.scopes, "sign_in_ready": r.auth_ref in ready}
            for r in await OAuthProviderRepo(s).list()]


@router.put("/vault/providers/{app}")
async def put_provider(app: str, body: ProviderBody, p: Principal = Depends(scoped("settings")),
                       s: AsyncSession = Depends(db), c: Container = Depends(container)) -> dict[str, Any]:
    if "admin" not in p.scopes:
        raise Forbidden("only admins can set up sign-in for an app")
    existing = await OAuthProviderRepo(s).get(app)
    if existing is None and not (body.authorize_url and body.token_url):
        raise BadRequest(f"no known sign-in endpoints for {app}: give authorize_url and token_url")
    fields: dict[str, Any] = {"client_id": body.client_id}
    if body.client_secret:
        fields["client_secret_enc"] = c.cipher.encrypt(body.client_secret)
    for k in ("authorize_url", "token_url", "refresh_url", "scopes", "display_name", "extra"):
        if getattr(body, k) is not None:
            fields[k] = getattr(body, k)
    await OAuthProviderRepo(s).upsert(app, **fields)
    return {"app": app, "sign_in_ready": True}


# ------------------------------------------------------------------ the connect flow (no Atlas login)
def _page(title: str, body: str, ok: bool = True) -> HTMLResponse:
    color = "#1d7f5c" if ok else "#b3412e"
    return HTMLResponse(
        f"<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title><body style='font:16px system-ui;max-width:520px;margin:48px auto;"
        f"padding:0 16px;color:#17202a'><h1 style='font-size:22px;color:{color}'>{html.escape(title)}</h1>{body}</body>",
        status_code=200 if ok else 400)


@router.get("/connect/{app}", response_model=None)
async def connect_start(app: str, t: str = Query(...), s: AsyncSession = Depends(db),
                        c: Container = Depends(container)) -> RedirectResponse | HTMLResponse:
    try:
        user_id = c.connections.verify_link(t, app)
    except PermissionError as e:
        return _page("Link expired", f"<p>{html.escape(str(e))}</p>", ok=False)
    if app in await c.oauth.ready_providers(s):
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
                         s: AsyncSession = Depends(db), c: Container = Depends(container)) -> HTMLResponse:
    try:
        user_id = c.connections.verify_link(t, app)
    except PermissionError as e:
        return _page("Link expired", f"<p>{html.escape(str(e))}</p>", ok=False)
    days = float(expires_days) if expires_days.strip() else None
    await c.connections.save(s, user_id, app, kind="api_key", secret=secret.strip(),
                             expires_at=time.time() + days * 86400 if days else None)
    await s.commit()
    resumed = await c.assistant.resume_after_connect(user_id, app)
    return _page(f"{app} connected", f"<p>Saved. {'Your request is continuing' if resumed else 'You can close this tab'}.</p>")


@router.get("/oauth/callback")
async def oauth_callback(state: str = Query(""), code: str = Query(""), error: str = Query(""),
                         s: AsyncSession = Depends(db), c: Container = Depends(container)) -> HTMLResponse:
    if error or not code:
        return _page("Sign-in cancelled", f"<p>{html.escape(error or 'No code was returned.')}</p>", ok=False)
    try:
        user_id, app, tokens = await c.oauth.finish(s, state, code)
    except OAuthError as e:
        return _page("Sign-in failed", f"<p>{html.escape(str(e))}</p>", ok=False)
    await c.connections.save_oauth(s, user_id, app, tokens)
    await s.commit()
    resumed = await c.assistant.resume_after_connect(user_id, app)
    return _page(f"Signed in to {app}", f"<p>{'Your request is continuing.' if resumed else 'You can close this tab.'}</p>")

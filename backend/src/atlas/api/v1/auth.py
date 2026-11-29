"""Accounts and sign-in.

Two kinds of client:
- the browser UI sends `X-Atlas-Client: web`. Its refresh token lives in an httpOnly, SameSite=Strict
  cookie scoped to /v1/auth, so page scripts never see it; the access token stays in memory.
  The custom header doubles as CSRF protection: other sites can't send it without a CORS preflight.
- apps (desktop, CLI, mobile) get the refresh token in the response body and keep it in the OS keychain.

Single-user (desktop) mode has no sign-up or passwords: /auth/desktop/open swaps the launch token (or the
app-lock passphrase) for the same kind of session. The account routes below answer 404 there.
"""
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, RateLimiter, accounts, bearer, client_ip, container, desktop, limiter, principal, signed_in
from atlas.container import Container
from atlas.core.errors import AppError, Unauthorized
from atlas.domain.models import Principal
from atlas.services.desktop import DesktopService

router = APIRouter(prefix="/auth", tags=["auth"])
ACCOUNTS = [Depends(accounts)]
COOKIE = "atlas_refresh"
COOKIE_PATH = "/v1/auth"


class Credentials(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=200)


class EmailBody(BaseModel):
    email: str = Field(max_length=320)


class TokenBody(BaseModel):
    token: str = Field(max_length=200)


class ResetBody(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=200)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


class RefreshBody(BaseModel):
    refresh_token: str | None = None


class LogoutAllBody(BaseModel):
    keep_current: bool = False


class OpenBody(BaseModel):
    launch_token: str = Field(default="", max_length=200)
    passphrase: str = Field(default="", max_length=200)


class LockBody(BaseModel):
    passphrase: str | None = Field(default=None, max_length=200)      # None removes the lock
    current_passphrase: str = Field(default="", max_length=200)


class DeviceBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(default_factory=lambda: ["device:files"])


def is_web(request: Request) -> bool:
    """Whether the request comes from the web app (it then gets its refresh token as an httpOnly cookie)."""
    return request.headers.get("x-atlas-client", "").lower() == "web"


def _ua(request: Request) -> str:
    return request.headers.get("user-agent", "")


def _set_cookie(response: Response, c: Container, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=c.settings.refresh_token_ttl_s, path=COOKIE_PATH, httponly=True,
                        secure=c.settings.secure_cookies, samesite="strict")


def _clear_cookie(response: Response, c: Container) -> None:
    response.delete_cookie(COOKIE, path=COOKIE_PATH, httponly=True, secure=c.settings.secure_cookies,
                           samesite="strict")


def _tokens_out(request: Request, response: Response, c: Container, out: dict[str, Any]) -> dict[str, Any]:
    if is_web(request):
        _set_cookie(response, c, out.pop("refresh_token"))
    return out


async def _limit(request: Request, rl: RateLimiter) -> None:
    await rl.check(client_ip(request), "auth")


# ------------------------------------------------------------------ sign-up and email links
@router.post("/register", status_code=201, dependencies=ACCOUNTS)
async def register(body: Credentials, request: Request, s: AsyncSession = DB,
                   c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """POST /v1/auth/register: create an account and send the email confirmation link."""
    await _limit(request, rl)
    return await c.auth.register(s, body.email, body.password)


@router.post("/verify-email", dependencies=ACCOUNTS)
async def verify_email(body: TokenBody, request: Request, s: AsyncSession = DB,
                       c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """POST /v1/auth/verify-email: confirm an email address with the token from the link."""
    await _limit(request, rl)
    return await c.auth.verify_email(s, body.token)


@router.post("/verify-email/resend", status_code=202, dependencies=ACCOUNTS)
async def resend_verification(body: EmailBody, request: Request, s: AsyncSession = DB,
                              c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, str]:
    """POST /v1/auth/verify-email/resend: send a new confirmation link, without saying whether the account exists."""
    await _limit(request, rl)
    await c.auth.resend_verification(s, body.email)
    return {"status": "if that account needs confirming, we sent a new link"}


@router.post("/password/forgot", status_code=202, dependencies=ACCOUNTS)
async def forgot_password(body: EmailBody, request: Request, s: AsyncSession = DB,
                          c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, str]:
    """POST /v1/auth/password/forgot: send a password reset link, without saying whether the account exists."""
    await _limit(request, rl)
    await c.auth.forgot_password(s, body.email)
    return {"status": "if that email has an account, we sent a reset link"}


@router.post("/password/reset", dependencies=ACCOUNTS)
async def reset_password(body: ResetBody, request: Request, s: AsyncSession = DB,
                         c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """POST /v1/auth/password/reset: set a new password with the token from the reset link."""
    await _limit(request, rl)
    return await c.auth.reset_password(s, body.token, body.password)


# ------------------------------------------------------------------ sign-in, refresh, sign-out
@router.post("/login", dependencies=ACCOUNTS)
async def login(body: Credentials, request: Request, response: Response, s: AsyncSession = DB,
                c: Container = Depends(container), rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """POST /v1/auth/login: sign in with email and password; returns an access token, and a refresh token (a cookie for
    the web app)."""
    await _limit(request, rl)
    out = await c.auth.login(s, body.email, body.password, client="web" if is_web(request) else "app",
                             ip=client_ip(request), user_agent=_ua(request))
    return _tokens_out(request, response, c, out)


@router.post("/refresh", response_model=None)
async def refresh(request: Request, response: Response, body: RefreshBody | None = None,
                  s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, Any] | JSONResponse:
    """POST /v1/auth/refresh: swap a refresh token for a new access token. Each refresh token works once."""
    token = (body.refresh_token if body else None) or (request.cookies.get(COOKIE) if is_web(request) else None)
    if not token:
        raise Unauthorized("no refresh token", code="session_ended")
    try:
        out = await c.auth.refresh(s, token, ip=client_ip(request), user_agent=_ua(request))
    except AppError as e:
        failed = JSONResponse(status_code=e.status, content={"error": {"code": e.code, "message": e.message}})
        if e.code == "session_ended" and is_web(request):
            _clear_cookie(failed, c)
        return failed
    return _tokens_out(request, response, c, out)


@router.post("/logout")
async def logout(request: Request, response: Response, body: RefreshBody | None = None,
                 creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                 s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, str]:
    """POST /v1/auth/logout: end this session."""
    refresh_token = (body.refresh_token if body else None) or (request.cookies.get(COOKIE) if is_web(request) else None)
    await c.auth.logout(s, access_token=creds.credentials if creds else None, refresh_token=refresh_token)
    if is_web(request):
        _clear_cookie(response, c)
    return {"status": "signed out"}


@router.post("/logout-all")
async def logout_all(request: Request, response: Response, body: LogoutAllBody | None = None,
                     p: Principal = Depends(signed_in), s: AsyncSession = DB,
                     c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/auth/logout-all: end every session of this account, optionally keeping the current one."""
    keep = bool(body and body.keep_current)
    ended = await c.auth.logout_all(s, p, keep_current=keep)
    if is_web(request) and not keep:
        _clear_cookie(response, c)
    return {"status": "signed out everywhere", "sessions_ended": ended}


# ------------------------------------------------------------------ single-user (desktop) mode
@router.get("/desktop")
async def desktop_status(s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, Any]:
    """Which sign-in this server uses: accounts, or the desktop launch token / app lock."""
    return await c.desktop.status(s) if c.desktop else {"single_user": False}


@router.post("/desktop/open")
async def desktop_open(body: OpenBody, request: Request, response: Response, s: AsyncSession = DB,
                       c: Container = Depends(container), d: DesktopService = Depends(desktop),
                       rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """POST /v1/auth/desktop/open: open the desktop app with its one-time launch token, or the app lock passphrase."""
    await _limit(request, rl)
    out = await d.open(s, launch_token=body.launch_token, passphrase=body.passphrase,
                       client="web" if is_web(request) else "app", ip=client_ip(request), user_agent=_ua(request))
    return _tokens_out(request, response, c, out)


@router.put("/desktop/lock")
async def desktop_lock(body: LockBody, request: Request, p: Principal = Depends(signed_in),
                       s: AsyncSession = DB, d: DesktopService = Depends(desktop),
                       rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """PUT /v1/auth/desktop/lock: turn the desktop app's passphrase lock on, change it, or turn it off."""
    await _limit(request, rl)
    return await d.set_lock(s, p, body.passphrase, body.current_passphrase)


# ------------------------------------------------------------------ the signed-in account
@router.get("/me")
async def me(p: Principal = Depends(principal), s: AsyncSession = DB,
             c: Container = Depends(container)) -> dict[str, Any]:
    """GET /v1/auth/me: who's signed in, and with which scopes."""
    return await c.auth.me(s, p)


@router.post("/password", dependencies=ACCOUNTS)
async def change_password(body: PasswordChange, request: Request, p: Principal = Depends(signed_in),
                          s: AsyncSession = DB, c: Container = Depends(container),
                          rl: RateLimiter = Depends(limiter)) -> dict[str, Any]:
    """POST /v1/auth/password: change the password, given the current one."""
    await _limit(request, rl)
    return await c.auth.change_password(s, p, body.current_password, body.new_password)


@router.get("/sessions")
async def sessions(p: Principal = Depends(signed_in), s: AsyncSession = DB,
                   c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/auth/sessions: where this account is signed in."""
    return await c.auth.sessions(s, p)


@router.delete("/sessions/{session_id}", status_code=204)
async def end_session(session_id: str, p: Principal = Depends(signed_in), s: AsyncSession = DB,
                      c: Container = Depends(container)) -> None:
    """DELETE /v1/auth/sessions/{id}: sign one of those sessions out."""
    await c.auth.end_session(s, p, session_id)


@router.post("/devices", status_code=201)
async def device(body: DeviceBody, p: Principal = Depends(signed_in), s: AsyncSession = DB,
                 c: Container = Depends(container)) -> dict[str, str]:
    """POST /v1/auth/devices: issue a long-lived token for a device or script, with limited scopes."""
    return await c.auth.issue_device_token(s, p.user_id, body.name, body.scopes)


@router.get("/devices")
async def devices(p: Principal = Depends(signed_in), s: AsyncSession = DB,
                  c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/auth/devices: the device tokens this account has issued."""
    return await c.auth.devices(s, p)


@router.delete("/devices/{device_id}", status_code=204)
async def revoke_device(device_id: str, p: Principal = Depends(signed_in), s: AsyncSession = DB,
                        c: Container = Depends(container)) -> None:
    """DELETE /v1/auth/devices/{id}: revoke a device token."""
    await c.auth.revoke_device(s, p, device_id)

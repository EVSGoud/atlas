"""FastAPI dependencies: container, authenticated principal, scopes, rate limits."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.container import Container
from atlas.core.errors import Forbidden, NotFound, Unauthorized
from atlas.domain.models import Principal
from atlas.infra.ratelimit import RateLimiter
from atlas.services.auth import require_scope
from atlas.services.desktop import DesktopService

bearer = HTTPBearer(auto_error=False)


def container(request: Request) -> Container:
    """The app's container, for routes that need its services."""
    return request.app.state.container  # type: ignore[no-any-return]


async def db(c: Container = Depends(container)) -> AsyncIterator[AsyncSession]:
    """A database session for one request. Used through DB, which commits it before the response is sent."""
    async with c.db.session() as s:
        yield s


# Every route takes its database session through this. scope="function": what the request wrote is saved before the
# reply goes out (FastAPI's default saves after it), so a client that acts on the reply at once finds it, e.g. the
# app's first request after the desktop sign-in made its session.
DB = Depends(db, scope="function")


async def principal(creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                    c: Container = Depends(container)) -> Principal:
    """The signed-in caller, from the bearer token. Raises Unauthorized without a valid one."""
    if creds is None:
        raise Unauthorized("missing bearer token")
    async with c.db.session() as s:
        return await c.auth.principal(s, creds.credentials)


async def signed_in(p: Principal = Depends(principal)) -> Principal:
    """Account management needs a real sign-in; a device token can't sign others out or mint more tokens."""
    if not p.session_id:
        raise Forbidden("sign in with your password to manage your account")
    return p


def accounts(c: Container = Depends(container)) -> None:
    """Sign-up, passwords and email links exist only where there are accounts (not in single-user mode)."""
    if c.settings.single_user:
        raise NotFound("this is a single-user app: there are no accounts to sign in to", code="single_user")


def desktop(c: Container = Depends(container)) -> DesktopService:
    """The desktop (single-user) service; NotFound when Atlas runs with accounts."""
    if c.desktop is None:
        raise NotFound("only in single-user (desktop) mode", code="not_single_user")
    return c.desktop


def scoped(scope: str) -> Callable[..., Principal]:
    """A dependency that gives the signed-in caller only if their token carries `scope`."""
    def dep(p: Principal = Depends(principal)) -> Principal:
        require_scope(p, scope)
        return p
    return dep


def limiter(request: Request) -> RateLimiter:
    """The app's rate limiter."""
    return request.app.state.limiter  # type: ignore[no-any-return]


def client_ip(request: Request) -> str:
    """The caller's address. Behind a load balancer this is right only when uvicorn trusts the
    proxy's X-Forwarded-For (ATLAS_FORWARDED_ALLOW_IPS)."""
    return request.client.host if request.client else "unknown"


__all__ = ["RateLimiter", "accounts", "bearer", "client_ip", "container", "db", "desktop", "limiter", "principal",
           "scoped", "signed_in"]

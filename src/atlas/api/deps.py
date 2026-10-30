"""FastAPI dependencies: container, authenticated principal, scopes, rate limits."""
from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.container import Container
from atlas.core.errors import RateLimited, Unauthorized
from atlas.domain.models import Principal
from atlas.services.auth import require_scope

bearer = HTTPBearer(auto_error=False)


def container(request: Request) -> Container:
    return request.app.state.container  # type: ignore[no-any-return]


async def db(c: Container = Depends(container)) -> AsyncIterator[AsyncSession]:
    async with c.db.session() as s:
        yield s


async def principal(creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                    c: Container = Depends(container)) -> Principal:
    if creds is None:
        raise Unauthorized("missing bearer token")
    async with c.db.session() as s:
        return await c.auth.principal(s, creds.credentials)


def scoped(scope: str) -> Callable[..., Principal]:
    def dep(p: Principal = Depends(principal)) -> Principal:
        require_scope(p, scope)
        return p
    return dep


class RateLimiter:
    """Token bucket per (user, bucket). In-process; put a shared limiter (Redis or the
    API gateway) in front when running several API replicas."""

    def __init__(self, rate_per_min: float = 30, burst: int = 10) -> None:
        self.rate, self.burst = rate_per_min / 60.0, burst
        self.state: dict[tuple[str, str], tuple[float, float]] = {}

    def check(self, user_id: str, bucket: str) -> None:
        now = time.time()
        tokens, last = self.state.get((user_id, bucket), (float(self.burst), now))
        tokens = min(self.burst, tokens + (now - last) * self.rate)
        if tokens < 1:
            raise RateLimited("rate limit exceeded")
        self.state[(user_id, bucket)] = (tokens - 1, now)


def limiter(request: Request) -> RateLimiter:
    return request.app.state.limiter  # type: ignore[no-any-return]

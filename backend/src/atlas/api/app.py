"""HTTP API factory. Every /v1 route except register/login/refresh needs a bearer token,
and the user id always comes from the token, never from the request.

In local mode the server is reachable from every website open in the browser (they can all send requests
to 127.0.0.1), so it also refuses requests whose Host isn't this computer (DNS rebinding) and requests from
other sites' pages (Origin), on top of needing a token."""
from __future__ import annotations

import asyncio
import mimetypes
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from atlas.api.deps import RateLimiter
from atlas.api.v1 import auth, chat, connections, conversations, library, models, policies, preferences, setup, tools, vault
from atlas.container import Container
from atlas.core.errors import AppError
from atlas.core.logging import request_id
from atlas.infra.queue.jobs import InProcessQueue
from atlas.infra.ratelimit import RedisRateLimiter

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# the web app's policy (frontend/nginx sends the same): only its own scripts, styles, fonts and API
WEB_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
           "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
for _type, _ext in (("text/javascript", ".js"), ("text/css", ".css"), ("font/woff2", ".woff2")):
    mimetypes.add_type(_type, _ext)          # Windows can map .js to text/plain, and browsers refuse such modules


def _hostname(value: str) -> str:
    return (urlsplit(f"//{value}").hostname or "").lower()


def create_app(c: Container, *, limiter: RateLimiter | None = None, run_startup: bool = True) -> FastAPI:
    """Build the FastAPI app around a container: security headers, error handling, the /v1 routes, the web app at /app
    on the desktop, and the startup and shutdown of the container and the run sweeper."""
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        sweeper = None
        if run_startup:
            await c.startup()
            if isinstance(c.queue, InProcessQueue):      # cloud workers sweep on a schedule instead
                sweeper = asyncio.create_task(c.assistant.keep_sweeping())
        yield
        if sweeper:
            sweeper.cancel()
        await c.shutdown()
        if isinstance(app.state.limiter, RedisRateLimiter):
            await app.state.limiter.close()

    app = FastAPI(title="Atlas", version="0.2.0", lifespan=lifespan)
    app.state.container = c
    if limiter is None:
        rates = {"auth": (c.settings.login_rate_per_min, max(5, int(c.settings.login_rate_per_min)))}
        limiter = (RedisRateLimiter(c.settings.redis_url, c.settings.chat_rate_per_min, rates=rates)
                   if c.settings.mode == "cloud" else RateLimiter(c.settings.chat_rate_per_min, rates=rates))
    app.state.limiter = limiter
    if c.settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=c.settings.cors_origins, allow_credentials=True,
                           allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def _request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        token = request_id.set(rid)
        try:
            response = await call_next(request)
        finally:
            request_id.reset(token)
        response.headers["x-request-id"] = rid
        h = response.headers
        h.setdefault("x-content-type-options", "nosniff")
        h.setdefault("x-frame-options", "DENY")
        h.setdefault("referrer-policy", "no-referrer")
        if request.url.path.startswith("/v1/auth"):
            h.setdefault("cache-control", "no-store")
        elif request.url.path.startswith("/app"):
            h.setdefault("content-security-policy", WEB_CSP)
            h.setdefault("cache-control", "no-cache")
        if c.settings.secure_cookies:
            h.setdefault("strict-transport-security", "max-age=31536000; includeSubDomains")
        return response

    if c.settings.mode == "local":
        allowed_origins = set(c.settings.cors_origins)

        @app.middleware("http")
        async def _this_computer_only(request: Request, call_next):  # type: ignore[no-untyped-def]
            if _hostname(request.headers.get("host", "")) not in LOOPBACK:
                return _refuse(400, "wrong_host", "local Atlas only answers requests addressed to this computer")
            origin = request.headers.get("origin")
            if origin is not None and origin not in allowed_origins and _hostname(urlsplit(origin).netloc) not in LOOPBACK:
                return _refuse(403, "foreign_origin", "requests from other websites are refused")
            return await call_next(request)

    @app.exception_handler(AppError)
    async def _app_error(_: Request, e: AppError) -> JSONResponse:
        return JSONResponse(status_code=e.status, content={"error": {"code": e.code, "message": e.message}})

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, object]:
        """Liveness: the process is up."""
        return {"status": "ok", "mode": c.settings.mode, "single_user": bool(c.settings.single_user)}

    @app.get("/readyz", tags=["ops"], response_model=None)
    async def readyz() -> dict[str, object] | JSONResponse:
        """Readiness: the database (and Redis, in cloud mode) answer. Load balancers route on this."""
        checks: dict[str, str] = {}
        try:
            await c.db.ping()
            checks["database"] = "ok"
        except Exception as e:  # noqa: BLE001
            checks["database"] = f"error: {type(e).__name__}"
        if c.settings.mode == "cloud":
            try:
                await app.state.limiter.redis.ping()
                checks["redis"] = "ok"
            except Exception as e:  # noqa: BLE001
                checks["redis"] = f"error: {type(e).__name__}"
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse(status_code=200 if ok else 503, content={"status": "ok" if ok else "unavailable", **checks})

    web = c.settings.web_dir            # the browser UI is its own deployment (frontend/); local mode may serve it too
    if web and web.is_dir():
        app.mount("/app", StaticFiles(directory=web, html=True), name="web")

        @app.get("/", include_in_schema=False)
        async def home() -> RedirectResponse:
            return RedirectResponse("/app/")

    for module in (auth, setup, models, preferences, connections, vault, tools, policies, chat, conversations, library):
        app.include_router(module.router, prefix="/v1")
    return app


def _refuse(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})

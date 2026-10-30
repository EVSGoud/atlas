"""HTTP API factory. Every /v1 route except register/login/refresh needs a bearer token,
and the user id always comes from the token, never from the request."""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from atlas.api.deps import RateLimiter
from atlas.api.v1 import auth, chat, connections, models, policies, tools
from atlas.container import Container
from atlas.core.errors import AppError
from atlas.core.logging import request_id


def create_app(c: Container, *, limiter: RateLimiter | None = None, run_startup: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if run_startup:
            await c.startup()
        yield
        await c.shutdown()

    app = FastAPI(title="Atlas", version="0.2.0", lifespan=lifespan)
    app.state.container = c
    app.state.limiter = limiter or RateLimiter(rate_per_min=c.settings.chat_rate_per_min)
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
        return response

    @app.exception_handler(AppError)
    async def _app_error(_: Request, e: AppError) -> JSONResponse:
        return JSONResponse(status_code=e.status, content={"error": {"code": e.code, "message": e.message}})

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "mode": c.settings.mode}

    for module in (auth, models, connections, tools, policies, chat):
        app.include_router(module.router, prefix="/v1")
    return app

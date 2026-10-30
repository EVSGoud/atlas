"""HTTP API. Every route except registration/login requires a bearer token; the user id
always comes from the token, never from the request body."""
from __future__ import annotations

import time
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from atlas.adapters.mcp import McpServer
from atlas.assistant import Assistant
from atlas.auth.service_auth import AuthError, AuthService, require_scope
from atlas.models import Principal
from atlas.registry.ingest import ingest_mcp_tools

bearer = HTTPBearer(auto_error=False)


class Credentials(BaseModel):
    email: str
    password: str


class RefreshBody(BaseModel):
    refresh_token: str


class ChatBody(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=8000)


class ApproveBody(BaseModel):
    reject_branches: list[str] = Field(default_factory=list)
    cancel: bool = False
    grant: str | None = Field(default=None, pattern="^(session|always)$")


class AnswerBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class McpBody(BaseModel):
    app: str = Field(pattern=r"^[a-z0-9_]{2,32}$")
    url: str
    auth_ref: str | None = None


class RateLimiter:
    """Token bucket per (user, bucket)."""

    def __init__(self, rate_per_min: float = 30, burst: int = 10) -> None:
        self.rate, self.burst = rate_per_min / 60.0, burst
        self.state: dict[tuple[str, str], tuple[float, float]] = {}

    def check(self, user_id: str, bucket: str) -> None:
        now = time.time()
        tokens, last = self.state.get((user_id, bucket), (float(self.burst), now))
        tokens = min(self.burst, tokens + (now - last) * self.rate)
        if tokens < 1:
            raise HTTPException(429, "rate limit exceeded")
        self.state[(user_id, bucket)] = (tokens - 1, now)


def create_app(assistant: Assistant, auth: AuthService, limiter: RateLimiter | None = None) -> FastAPI:
    app = FastAPI(title="Atlas", version="0.1.0")
    limiter = limiter or RateLimiter()

    def principal(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
        if creds is None:
            raise HTTPException(401, "missing bearer token")
        try:
            return auth.principal(creds.credentials)
        except AuthError as e:
            raise HTTPException(401, str(e))

    def scoped(scope: str):
        def dep(p: Principal = Depends(principal)) -> Principal:
            try:
                require_scope(p, scope)
            except AuthError as e:
                raise HTTPException(403, str(e))
            return p
        return dep

    # ---------------- auth ----------------
    @app.post("/auth/register", status_code=201)
    def register(body: Credentials) -> dict[str, str]:
        try:
            user = auth.register(body.email, body.password)
        except AuthError as e:
            raise HTTPException(400, str(e))
        return {"user_id": user.id}

    @app.post("/auth/login")
    def login(body: Credentials) -> dict[str, str]:
        try:
            return auth.login(body.email, body.password)
        except AuthError as e:
            raise HTTPException(401, str(e))

    @app.post("/auth/refresh")
    def refresh(body: RefreshBody) -> dict[str, str]:
        try:
            return auth.rotate(body.refresh_token)
        except AuthError as e:
            raise HTTPException(401, str(e))

    @app.post("/auth/logout")
    def logout(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict[str, str]:
        if creds:
            try:
                auth.logout(creds.credentials)
            except AuthError:
                pass
        return {"status": "logged out"}

    # ---------------- chat + runs ----------------
    @app.post("/chat")
    async def chat(body: ChatBody, p: Principal = Depends(scoped("chat"))) -> dict[str, Any]:
        limiter.check(p.user_id, "chat")
        try:
            return await assistant.handle(p, body.session_id, body.message)
        except PermissionError as e:
            raise HTTPException(403, str(e))

    def _run(p: Principal, run_id: str):
        try:
            return assistant.get_run(p, run_id)
        except KeyError:
            raise HTTPException(404, "run not found")

    @app.get("/runs/{run_id}")
    def get_run(run_id: str, p: Principal = Depends(scoped("runs"))) -> dict[str, Any]:
        return assistant.view(_run(p, run_id))

    @app.get("/runs/{run_id}/trace")
    def get_trace(run_id: str, p: Principal = Depends(scoped("runs"))) -> list[dict[str, Any]]:
        return _run(p, run_id).trace

    @app.post("/runs/{run_id}/approve")
    async def approve(run_id: str, body: ApproveBody, p: Principal = Depends(scoped("runs"))) -> dict[str, Any]:
        _run(p, run_id)
        try:
            return await assistant.approve(p, run_id, reject_branches=body.reject_branches,
                                           cancel=body.cancel, grant=body.grant)
        except ValueError as e:
            raise HTTPException(409, str(e))

    @app.post("/runs/{run_id}/answer")
    async def answer(run_id: str, body: AnswerBody, p: Principal = Depends(scoped("runs"))) -> dict[str, Any]:
        _run(p, run_id)
        try:
            return await assistant.answer(p, run_id, body.text)
        except ValueError as e:
            raise HTTPException(409, str(e))

    @app.post("/runs/{run_id}/undo")
    async def undo(run_id: str, p: Principal = Depends(scoped("runs"))) -> dict[str, Any]:
        _run(p, run_id)
        return await assistant.undo(p, run_id)

    # ---------------- tools ----------------
    @app.get("/tools")
    def tools(p: Principal = Depends(scoped("tools:read"))) -> list[dict[str, Any]]:
        return [{**c.for_model(), "app": c.app, "risk": c.risk.value, "owner": c.owner}
                for c in assistant.catalog.visible_to(p.user_id) if assistant.policy.can_offer(p, c)]

    @app.post("/tools/mcp")
    async def add_mcp_server(body: McpBody, request: Request,
                             p: Principal = Depends(scoped("tools:write"))) -> dict[str, Any]:
        limiter.check(p.user_id, "tools")
        if not body.url.startswith("https://") and not body.url.startswith("http://localhost"):
            raise HTTPException(400, "MCP server URL must use https")
        mcp = assistant.executor.adapters["mcp"]
        server_id = f"{p.user_id}:{body.app}"
        mcp.register_server(McpServer(server_id=server_id, owner=p.user_id, url=body.url, auth_ref=body.auth_ref))
        headers = assistant.vault.auth_headers(p.user_id, body.auth_ref) if body.auth_ref else {}
        try:
            listed = await mcp.list_tools(server_id, headers)
        except Exception as e:
            raise HTTPException(502, f"could not list tools: {e}")
        report = ingest_mcp_tools(assistant.catalog, owner=p.user_id, app=body.app, server_id=server_id,
                                  tools=listed, auth_ref=body.auth_ref)
        return {"server_id": server_id, **report}

    return app

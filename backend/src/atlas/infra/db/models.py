"""ORM tables. Every user-owned row carries user_id; repositories always filter on it."""
from __future__ import annotations

import time
import uuid
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from atlas.infra.db.types import SealedJSON, SealedText, VectorType


def new_id() -> str:
    """A new random id for a row."""
    return uuid.uuid4().hex


def now() -> float:
    """The time now, in seconds since the epoch."""
    return time.time()


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


# ------------------------------------------------------------------ identity
class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(16), default="user")          # user | admin
    scopes: Mapped[list[Any]] = mapped_column(JSON, default=list)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[float] = mapped_column(Float, default=0.0)
    email_verified_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    password_changed_at: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[float] = mapped_column(Float, default=now)


class AuthSession(Base):
    """One signed-in browser or app. Access tokens carry its id, so ending the session
    ends every token issued for it at once."""
    __tablename__ = "auth_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    client: Mapped[str] = mapped_column(String(16), default="app")         # web (cookie) | app (token in body)
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)
    last_used_at: Mapped[float] = mapped_column(Float, default=now)
    expires_at: Mapped[float] = mapped_column(Float)
    revoked_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    revoke_reason: Mapped[str] = mapped_column(String(32), default="")
    idle_s: Mapped[int] = mapped_column(Integer, default=0)                # ends after this long unused (0: the normal TTL)


class RefreshToken(Base):
    """Stored only as a hash. Each one works once; using an old one again ends its session."""
    __tablename__ = "refresh_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("auth_sessions.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[float] = mapped_column(Float)
    used_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class EmailToken(Base):
    """Single-use links sent by email: confirm the address, or reset the password."""
    __tablename__ = "email_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(16))                       # verify | reset
    expires_at: Mapped[float] = mapped_column(Float)
    used_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=now)


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    scopes: Mapped[list[Any]] = mapped_column(JSON, default=list)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    last_used_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    revoked_at: Mapped[float | None] = mapped_column(Float, nullable=True)


# ------------------------------------------------------------------ per-user settings
class LlmProfile(Base):
    __tablename__ = "llm_profiles"
    __table_args__ = (UniqueConstraint("user_id", "name"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(32))     # anthropic | openai | openai_compatible | voyage
    role: Mapped[str] = mapped_column(String(16))         # main | small | embedding
    base_url: Mapped[str] = mapped_column(String(500), default="")
    model: Mapped[str] = mapped_column(String(200))
    api_key_enc: Mapped[str] = mapped_column(Text, default="")
    structured_mode: Mapped[str] = mapped_column(String(16), default="tools")   # tools | json
    extra_headers: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    is_default: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[float] = mapped_column(Float, default=now)


# ------------------------------------------------------------------ app connections
class Connection(Base):
    __tablename__ = "connections"
    __table_args__ = (UniqueConstraint("user_id", "auth_ref"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    auth_ref: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(16), default="token")   # token | api_key | oauth2 | nango
    secret_enc: Mapped[str] = mapped_column(Text, default="")        # token / API key / OAuth access token
    external_id: Mapped[str] = mapped_column(String(200), default="")  # e.g. Nango connection id
    created_at: Mapped[float] = mapped_column(Float, default=now)
    # the user's vault: what this credential is and whether it still works
    label: Mapped[str] = mapped_column(String(100), default="")
    refresh_enc: Mapped[str] = mapped_column(Text, default="")       # OAuth refresh token
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    scopes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | expired | invalid
    last_error: Mapped[str] = mapped_column(Text, default="")
    last_used_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class OAuthState(Base):
    """One sign-in attempt: ties the provider's callback to a user, an app and a PKCE verifier."""
    __tablename__ = "oauth_states"
    state: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    auth_ref: Mapped[str] = mapped_column(String(100))
    verifier: Mapped[str] = mapped_column(String(128))
    scopes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class OAuthProvider(Base):
    """How to sign in to one app: endpoints (from an imported catalog such as ACI) plus the
    OAuth client the operator registered with that provider (secret stored encrypted)."""
    __tablename__ = "oauth_providers"
    auth_ref: Mapped[str] = mapped_column(String(100), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(100), default="")
    authorize_url: Mapped[str] = mapped_column(Text)
    token_url: Mapped[str] = mapped_column(Text)
    refresh_url: Mapped[str] = mapped_column(Text, default="")
    scopes: Mapped[str] = mapped_column(Text, default="")
    client_id: Mapped[str] = mapped_column(String(300), default="")
    client_secret_enc: Mapped[str] = mapped_column(Text, default="")
    extra: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)   # e.g. {"access_type": "offline"}
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class McpServerRow(Base):
    __tablename__ = "mcp_servers"
    __table_args__ = (UniqueConstraint("user_id", "app"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    app: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(String(500))       # a local server: "local: <its command>", for display
    auth_ref: Mapped[str | None] = mapped_column(String(100), nullable=True)
    command: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)   # a program on this computer (stdio)
    env_enc: Mapped[str] = mapped_column(Text, default="")                   # its environment variables, encrypted
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | indexing | ready | needs_sign_in | error
    error: Mapped[str] = mapped_column(Text, default="")
    report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


# ------------------------------------------------------------------ tool registry
class ToolRow(Base):
    __tablename__ = "tools"
    __table_args__ = (UniqueConstraint("owner_id", "name"), Index("ix_tools_owner", "owner_id"))
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    name: Mapped[str] = mapped_column(String(160))
    app: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))
    server_id: Mapped[str | None] = mapped_column(ForeignKey("mcp_servers.id", ondelete="CASCADE"), nullable=True)
    card: Mapped[dict[str, Any]] = mapped_column(JSON)          # full ToolCard incl. binding
    schema_hash: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class ToolView(Base):
    """One searchable text per tool view: description, each example query, each capability."""
    __tablename__ = "tool_views"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    tool_id: Mapped[str] = mapped_column(ForeignKey("tools.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    text: Mapped[str] = mapped_column(Text)


class ToolViewEmbedding(Base):
    """Embeddings are stored per embedding space ("provider:model") because users bring
    their own embedding models; system tools are embedded lazily in each space used."""
    __tablename__ = "tool_view_embeddings"
    view_id: Mapped[str] = mapped_column(ForeignKey("tool_views.id", ondelete="CASCADE"), primary_key=True)
    space: Mapped[str] = mapped_column(String(200), primary_key=True)
    vector: Mapped[list[float]] = mapped_column(VectorType())


class UserToolSetting(Base):
    __tablename__ = "user_tool_settings"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    tool_id: Mapped[str] = mapped_column(ForeignKey("tools.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


# ------------------------------------------------------------------ permissions
class PolicyRow(Base):
    __tablename__ = "policies"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"),
                                                nullable=True, index=True)   # NULL = org-wide
    rule: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[float] = mapped_column(Float, default=now)


class GrantRow(Base):
    __tablename__ = "grants"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tool: Mapped[str] = mapped_column(String(160))
    lifetime: Mapped[str] = mapped_column(String(16))
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=now)


class AuditRow(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    tool: Mapped[str] = mapped_column(String(160))
    effect: Mapped[str] = mapped_column(String(8))
    reasons: Mapped[list[Any]] = mapped_column(SealedJSON, default=list)
    context: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[float] = mapped_column(Float, default=now)


class RunResult(Base):
    """A large tool result, stored once instead of inside every save of its run (see AssistantService._stored)."""
    __tablename__ = "run_results"
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    digest: Mapped[str] = mapped_column(String(32))
    data: Mapped[Any] = mapped_column(SealedJSON)


class AuditEvent(Base):
    """Append-only: what was asked, planned, called, returned, approved and blocked. Rows have no foreign keys, so they
    outlive the chat they came from. `detail` is encrypted; the columns beside it are what you filter on."""
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event: Mapped[str] = mapped_column(String(40))
    tool: Mapped[str | None] = mapped_column(String(160), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(SealedJSON, default=dict)
    created_at: Mapped[float] = mapped_column(Float, default=now, index=True)


# ------------------------------------------------------------------ conversations and runs
class SessionRow(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    cache: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    title: Mapped[str | None] = mapped_column(SealedText, nullable=True)
    summary: Mapped[str | None] = mapped_column(SealedText, nullable=True)      # the chat so far, up to summarized_until
    summarized_until: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class RunRow(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str] = mapped_column(String(64))
    request: Mapped[str] = mapped_column(SealedText)
    # queued | planning | running | waiting | done | failed | cancelled | expired | refused
    status: Mapped[str] = mapped_column(String(16))
    snapshot: Mapped[dict[str, Any]] = mapped_column(SealedJSON, default=dict)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    updated_at: Mapped[float] = mapped_column(Float, default=now)


class Memory(Base):
    __tablename__ = "memories"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(SealedJSON)


class AppMeta(Base):
    __tablename__ = "app_meta"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(200))

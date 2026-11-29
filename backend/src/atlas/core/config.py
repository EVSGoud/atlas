"""All configuration comes from environment variables (prefix ATLAS_) or a .env file.

ATLAS_MODE=local  -> SQLite in the user's data folder, in-process queue, localhost endpoints allowed.
ATLAS_MODE=cloud  -> Postgres + pgvector, Redis/arq queue, strict outbound URL checks, secrets required.
"""
from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ATLAS_", env_file=".env", extra="ignore")

    mode: Literal["local", "cloud"] = "local"
    data_dir: Path = Field(default_factory=lambda: Path.home() / ".atlas")
    database_url: str = ""                       # default depends on mode
    redis_url: str = "redis://localhost:6379/0"
    queue: Literal["inprocess", "arq"] | None = None

    # security
    secret_key: str = ""                         # JWT signing; auto-generated + persisted in local mode
    previous_secret_keys: list[str] = Field(default_factory=list)   # still accepted while rotating keys
    encryption_key: str = ""                     # Fernet key for stored credentials; same rule
    keychain: bool = True                        # local mode: keep both keys in the OS keychain, not in data_dir
    allow_private_endpoints: bool | None = None  # user-supplied URLs may target localhost/private IPs
    cors_origins: list[str] = Field(default_factory=list)
    access_token_ttl_s: int = 15 * 60
    refresh_token_ttl_s: int = 30 * 24 * 3600
    open_registration: bool = True
    # local mode is one person's app by default: no accounts, the window opens it with a per-launch token,
    # and an optional passphrase locks it. Set false to run local mode with sign-up and passwords.
    single_user: bool | None = None
    app_lock_idle_s: int = 15 * 60               # with a passphrase set: sign out after this long unused
    # accounts: the first sign-up becomes admin (local only by default; in cloud, use `atlas create-admin`),
    # and new accounts must confirm their email before signing in (cloud default)
    first_user_admin: bool | None = None
    require_email_verification: bool | None = None
    email_token_ttl_s: int = 24 * 3600            # verification link
    reset_token_ttl_s: int = 3600                 # password-reset link
    login_rate_per_min: float = 10.0              # per client IP, on sign-in / sign-up / reset requests
    forwarded_allow_ips: str = "127.0.0.1"        # proxies whose X-Forwarded-For is trusted for the client IP

    # outgoing email (any SMTP provider: SES, Postmark, SendGrid, Mailgun; Mailpit locally)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_security: Literal["starttls", "ssl", "none"] = "none"
    email_from: str = "Atlas <no-reply@atlas.local>"

    # server-wide fallback models (used when a user has no profile of that role): a hosted API under the
    # operator's key, or a model server the operator runs (vLLM, Ollama, TGI: openai_compatible). Operator-set,
    # so these may point at private addresses even in cloud mode.
    default_llm_provider: Literal["anthropic", "openai", "openai_compatible", "ollama", ""] = ""
    default_llm_base_url: str = ""
    default_llm_api_key: str = ""
    default_llm_model: str = ""
    default_small_llm_model: str = ""
    default_llm_structured_mode: Literal["tools", "json"] = "tools"   # json: for models without tool calling
    # tool search's embedding model. Local mode uses bge-small on this machine when the `library` extra is installed
    # (real semantic search, nothing leaves the laptop); otherwise "hashing", which only matches shared words
    default_embedding_provider: Literal["openai_compatible", "voyage", "hashing", "local", ""] = "hashing"
    default_embedding_base_url: str = ""
    default_embedding_api_key: str = ""
    default_embedding_model: str = ""
    # Ollama: the context window to ask for (Ollama's own default is 4096 tokens, and a longer prompt is cut from
    # the start without an error), and how long a model stays loaded after a call (reloading takes seconds)
    ollama_context_tokens: int = 8192
    ollama_keep_alive: str = "30m"
    # every Ollama call asks for structured JSON (a plan, a decision, a reply): sample greedily so the same request
    # gets the same plan, and skip hidden reasoning (qwen3 and similar think by default: many slow tokens per call)
    ollama_temperature: float = 0.0
    ollama_think: bool = False

    # app connections: when to ask (at the step that needs the app, or for all apps before a run
    # starts), OAuth clients per app ({"gmail": {"client_id": "...", "client_secret": "..."}}; endpoints
    # come from imported catalogs), and how long a connect link stays valid
    connect_mode: Literal["at_step", "upfront"] = "at_step"
    oauth_clients: dict[str, dict[str, Any]] = Field(default_factory=dict)
    connect_link_ttl_s: int = 1800
    # a write that leaves this computer (an HTTP or MCP tool) and carries data from earlier steps pauses
    # for the user to see its exact arguments: what a planted instruction in a file or email would need
    confirm_outbound: bool = True

    # Nango (optional) holds OAuth tokens for app connections
    nango_url: str = ""
    nango_secret_key: str = ""

    # limits
    tool_budget: int = 25                        # tools in the planner's menu: the most relevant, stable between turns
    max_llm_calls_per_run: int = 30              # a backstop: loops are caught earlier (services/executor.MAX_STALLED)
    max_tokens_per_run: int = 150_000            # model tokens in + out per request, as providers report them
    elicit_wait_s: float = 120.0                 # how long a tool's question to you is held open before the run pauses
    max_tool_calls_per_run: int = 60
    run_timeout_s: float = 600.0                 # working time for a whole run; pauses don't count
    approval_ttl_s: int = 24 * 3600              # a paused run stops if nobody answers within this
    question_ttl_s: int = 7 * 24 * 3600          # the same for questions and app sign-ins
    chat_rate_per_min: float = 30.0

    plugins: list[str] = Field(default_factory=list)   # modules registering native tools
    laptop_root: Path | None = None              # atlas.plugins.laptop file tools stay inside this (default: home)
    library_roots: list[Path] = Field(default_factory=list)   # folders atlas.library indexes (local mode)
    library_process: bool = True                 # index in a separate, low-priority process (false: a thread)
    public_base_url: str = "http://127.0.0.1:8000"   # where browsers reach the API (OAuth callbacks, connect links)
    mcp_registry_url: str = "https://registry.modelcontextprotocol.io"   # where "Browse servers" looks
    web_url: str = ""                            # the web app, for links in emails (default: public_base_url + /app/)
    web_dir: Path | None = None                  # serve the web UI at /app; local mode finds it by itself

    log_level: str = "INFO"
    log_json: bool = False

    @model_validator(mode="after")
    def _defaults(self) -> Settings:
        if not self.database_url:
            if self.mode == "cloud":
                raise ValueError("ATLAS_DATABASE_URL is required in cloud mode")
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.data_dir.chmod(0o700)                 # the user's data stays private on shared machines
            self.database_url = f"sqlite+aiosqlite:///{self.data_dir / 'atlas.db'}"
        if self.web_dir is None and self.mode == "local":
            self.web_dir = _bundled_web_dir()
        if not self.web_url:
            self.web_url = self.public_base_url.rstrip("/") + "/app/"
        if self.queue is None:
            self.queue = "arq" if self.mode == "cloud" else "inprocess"
        if self.allow_private_endpoints is None:
            self.allow_private_endpoints = self.mode == "local"
        if self.first_user_admin is None:
            self.first_user_admin = self.mode == "local"
        if self.single_user is None:
            self.single_user = self.mode == "local"
        if self.single_user and "plugins" not in self.model_fields_set:
            self.plugins = ["atlas.plugins.laptop", "atlas.plugins.library"]    # the desktop app's own tools
        if (self.mode == "local" and "default_embedding_provider" not in self.model_fields_set
                and importlib.util.find_spec("sentence_transformers") is not None):
            self.default_embedding_provider = "local"                          # bge-small, already used by the library
        if self.require_email_verification is None:
            self.require_email_verification = self.mode == "cloud"
        if self.mode == "cloud":
            if self.single_user:
                raise ValueError("ATLAS_SINGLE_USER is for local mode; cloud mode always has accounts")
            missing = [n for n in ("secret_key", "encryption_key") if not getattr(self, n)]
            if missing:
                raise ValueError(f"cloud mode requires ATLAS_{missing[0].upper()}")
            if len(self.secret_key) < 32:
                raise ValueError("ATLAS_SECRET_KEY must be at least 32 characters")
            if self.require_email_verification and not self.smtp_host:
                raise ValueError("cloud mode sends verification emails: set ATLAS_SMTP_HOST "
                                 "(or ATLAS_REQUIRE_EMAIL_VERIFICATION=false)")
        else:
            self.secret_key = self.secret_key or _local_secret(self.data_dir, "jwt.key", _token, self.keychain)
            self.encryption_key = self.encryption_key or _local_secret(self.data_dir, "fernet.key", _fernet,
                                                                       self.keychain)
        return self

    @property
    def secure_cookies(self) -> bool:
        """Whether cookies are marked Secure (the public address is https)."""
        return self.public_base_url.startswith("https://")

    @property
    def is_postgres(self) -> bool:
        """Whether the database is Postgres (cloud) rather than SQLite (local)."""
        return self.database_url.startswith("postgresql")


def _bundled_web_dir() -> Path | None:
    """The web app shipped inside the package (`make dist` copies it there), else the repo's frontend/."""
    up = Path(__file__).resolve().parents                  # atlas/core/config.py; repo/backend/src/atlas/...
    for candidate in (up[1] / "web", *([up[4] / "frontend" / "public"] if len(up) > 4 else [])):
        if (candidate / "index.html").is_file():
            return candidate
    return None


def _token() -> str:
    import secrets
    return secrets.token_urlsafe(48)


def _fernet() -> str:
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode()


def _local_secret(data_dir: Path, name: str, make, keychain: bool) -> str:  # type: ignore[no-untyped-def]
    """Local mode: a secret kept in the OS keychain (Windows Credential Manager, macOS Keychain, Secret
    Service), so a copy of the data folder alone can't decrypt the saved API keys. A key file from before
    moves into the keychain. Without a usable keychain it stays a file only this user can read.

    `<name>.keychain` (not secret) names the keychain entry, so the folder can move; while it exists a
    missing entry is an error, never a reason to make a new key that can't read the old data."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path, marker = data_dir / name, data_dir / f"{name}.keychain"
    if marker.exists():
        value = _Keychain(marker.read_text().strip()).get()
        if not value:
            raise ValueError(f"Atlas's {name} is in the OS keychain but couldn't be read; unlock the keychain "
                               f"(or set ATLAS_KEYCHAIN=false and restore {path} from a backup)")
        return value
    value = path.read_text().strip() if path.exists() else make()
    if keychain:
        import secrets
        entry = f"{name}:{secrets.token_hex(8)}"
        if _Keychain(entry).put(value):
            marker.write_text(entry)
            path.unlink(missing_ok=True)
            return value
    if not path.exists():
        path.write_text(value)
        path.chmod(0o600)
    return value


class _Keychain:
    SERVICE = "atlas-assistant"

    def __init__(self, account: str) -> None:
        self.account = account

    def get(self) -> str | None:
        """The key from the OS keychain, or None if there's no keychain or nothing stored."""
        try:
            import keyring
            return keyring.get_password(self.SERVICE, self.account)
        except Exception:                      # no keyring package, no backend (headless Linux), locked
            return None

    def put(self, value: str) -> bool:
        """Store the key in the OS keychain; whether it's really there afterwards."""
        try:
            import keyring
            keyring.set_password(self.SERVICE, self.account, value)
            return keyring.get_password(self.SERVICE, self.account) == value
        except Exception:
            import logging
            logging.getLogger("atlas.config").warning("no usable OS keychain; keeping keys in the data folder")
            return False


@lru_cache
def get_settings() -> Settings:
    """The settings, read once from the environment and .env."""
    return Settings()

"""All configuration comes from environment variables (prefix ATLAS_) or a .env file.

ATLAS_MODE=local  -> SQLite in the user's data folder, in-process queue, localhost endpoints allowed.
ATLAS_MODE=cloud  -> Postgres + pgvector, Redis/arq queue, strict outbound URL checks, secrets required.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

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
    encryption_key: str = ""                     # Fernet key for stored credentials; same rule
    allow_private_endpoints: bool | None = None  # user-supplied URLs may target localhost/private IPs
    cors_origins: list[str] = Field(default_factory=list)
    access_token_ttl_s: int = 15 * 60
    refresh_token_ttl_s: int = 30 * 24 * 3600
    open_registration: bool = True

    # server-wide fallback models (used when a user has no profile of that role)
    default_llm_provider: Literal["anthropic", "openai", "openai_compatible", ""] = ""
    default_llm_base_url: str = ""
    default_llm_api_key: str = ""
    default_llm_model: str = ""
    default_small_llm_model: str = ""
    default_embedding_provider: Literal["openai_compatible", "voyage", "hashing", ""] = "hashing"
    default_embedding_base_url: str = ""
    default_embedding_api_key: str = ""
    default_embedding_model: str = ""

    # Nango (optional) holds OAuth tokens for app connections
    nango_url: str = ""
    nango_secret_key: str = ""

    # limits
    tool_budget: int = 12
    max_llm_calls_per_run: int = 10
    max_tool_calls_per_run: int = 60
    run_timeout_s: float = 300.0
    chat_rate_per_min: float = 30.0

    plugins: list[str] = Field(default_factory=list)   # modules registering native tools
    public_base_url: str = "http://127.0.0.1:8000"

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
        if self.queue is None:
            self.queue = "arq" if self.mode == "cloud" else "inprocess"
        if self.allow_private_endpoints is None:
            self.allow_private_endpoints = self.mode == "local"
        if self.mode == "cloud":
            missing = [n for n in ("secret_key", "encryption_key") if not getattr(self, n)]
            if missing:
                raise ValueError(f"cloud mode requires ATLAS_{missing[0].upper()}")
        else:
            self.secret_key = self.secret_key or _local_secret(self.data_dir, "jwt.key", _token)
            self.encryption_key = self.encryption_key or _local_secret(self.data_dir, "fernet.key", _fernet)
        return self

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")


def _token() -> str:
    import secrets
    return secrets.token_urlsafe(48)


def _fernet() -> str:
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode()


def _local_secret(data_dir: Path, name: str, make) -> str:  # type: ignore[no-untyped-def]
    """Local mode: secrets live in the user's data folder, readable only by them."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / name
    if path.exists():
        return path.read_text().strip()
    value = make()
    path.write_text(value)
    path.chmod(0o600)
    return value


@lru_cache
def get_settings() -> Settings:
    return Settings()

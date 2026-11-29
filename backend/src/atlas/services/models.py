"""Per-user model configuration (bring your own LLM and embeddings).

Resolution order for each role: the user's default profile for that role -> the server's
default from settings -> (embeddings only) the offline hashing embedder.
API keys are encrypted at rest and never returned by the API or shown to a model.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.errors import BadRequest, NotFound
from atlas.core.security import Cipher, check_outbound_url, mask
from atlas.infra.db.models import LlmProfile
from atlas.infra.db.repositories import LlmProfileRepo
from atlas.infra.embeddings.providers import Embedder, HashingEmbedder, LocalEmbedder, OpenAICompatEmbedder, VoyageEmbedder
from atlas.infra.llm.base import LLM, LLMError
from atlas.infra.llm.providers import ChatProvider, ModelConfig, RoleLLM, ServiceAccountToken

CHAT_PROVIDERS = {"anthropic", "openai", "openai_compatible", "ollama", "gemini", "vertex"}
EMBED_PROVIDERS = {"openai", "openai_compatible", "voyage", "hashing", "local"}


@dataclass
class UserModels:
    llm: LLM | None
    embedder: Embedder


class ModelService:
    def __init__(self, settings: Settings, cipher: Cipher,
                 http_factory: Callable[[], httpx.AsyncClient] | None = None) -> None:
        self.settings, self.cipher = settings, cipher
        self.http_factory = http_factory or (lambda: httpx.AsyncClient(timeout=90))
        # test/demo seam: force a specific LLM for every user (never set in production)
        self.llm_override: Callable[[str], LLM] | None = None

    # ---------------------------------------------------------------- CRUD
    async def create_profile(self, s: AsyncSession, user_id: str, *, name: str, provider: str, role: str,
                             model: str, api_key: str = "", base_url: str = "", structured_mode: str = "tools",
                             extra_headers: dict[str, str] | None = None, is_default: bool = True) -> dict[str, Any]:
        """Add a model profile (main, small or embedding), with its key encrypted. Checks the provider and address first."""
        if role not in ("main", "small", "embedding"):
            raise BadRequest("role must be main, small or embedding")
        allowed = EMBED_PROVIDERS if role == "embedding" else CHAT_PROVIDERS
        if provider not in allowed:
            raise BadRequest(f"provider for role {role} must be one of {sorted(allowed)}")
        if provider in ("openai_compatible", "vertex") and not base_url:
            raise BadRequest(f"{provider} needs base_url (presets fill it in: GET /v1/models/presets)")
        if provider == "vertex":
            try:
                ServiceAccountToken(api_key, httpx.AsyncClient())      # fails fast on a malformed key
            except LLMError as e:
                raise BadRequest(str(e)) from e
        if base_url:
            check_outbound_url(base_url, allow_private=bool(self.settings.allow_private_endpoints))
        if structured_mode not in ("tools", "json"):
            raise BadRequest("structured_mode must be tools or json")
        row = await LlmProfileRepo(s, user_id).create(
            name=name, provider=provider, role=role, model=model, base_url=base_url,
            api_key_enc=self.cipher.encrypt(api_key) if api_key else "", structured_mode=structured_mode,
            extra_headers=extra_headers or {}, is_default=is_default)
        return self.public(row)

    async def profiles(self, s: AsyncSession, user_id: str) -> list[dict[str, Any]]:
        """This person's model profiles, keys masked."""
        return [self.public(r) for r in await LlmProfileRepo(s, user_id).list()]

    async def has_own(self, s: AsyncSession, user_id: str) -> bool:
        """Whether the person set up a model of their own (not the platform's default)."""
        return bool(await LlmProfileRepo(s, user_id).list())

    @property
    def has_default(self) -> bool:
        """Whether the server has a default model for people who haven't set up their own."""
        return bool(self.settings.default_llm_provider and self.settings.default_llm_model)

    def public(self, row: LlmProfile) -> dict[str, Any]:
        """What the API shows: never the key itself."""
        key = self.cipher.decrypt(row.api_key_enc) if row.api_key_enc else ""
        return {"id": row.id, "name": row.name, "provider": row.provider, "role": row.role, "model": row.model,
                "base_url": row.base_url, "structured_mode": row.structured_mode, "is_default": row.is_default,
                "api_key": mask(key), "extra_headers": sorted(row.extra_headers)}

    # ---------------------------------------------------------------- resolution
    def _chat_from_row(self, row: LlmProfile) -> ChatProvider:
        return ChatProvider(ModelConfig(
            provider=row.provider, model=row.model, base_url=row.base_url,
            api_key=self.cipher.decrypt(row.api_key_enc) if row.api_key_enc else "",
            structured_mode=row.structured_mode, extra_headers=dict(row.extra_headers),
            context_tokens=self.settings.ollama_context_tokens, keep_alive=self.settings.ollama_keep_alive,
            temperature=self.settings.ollama_temperature, think=self.settings.ollama_think),
            client=self.http_factory())

    def _default_chat(self, small: bool) -> ChatProvider | None:
        st = self.settings
        model = (st.default_small_llm_model if small else "") or st.default_llm_model
        if not st.default_llm_provider or not model:
            return None
        return ChatProvider(ModelConfig(provider=st.default_llm_provider, model=model, api_key=st.default_llm_api_key,
                                        base_url=st.default_llm_base_url,
                                        structured_mode=st.default_llm_structured_mode,
                                        context_tokens=st.ollama_context_tokens, keep_alive=st.ollama_keep_alive,
                                        temperature=st.ollama_temperature, think=st.ollama_think),
                            client=self.http_factory())

    def _embedder_from(self, provider: str, model: str, api_key: str, base_url: str) -> Embedder:
        if provider == "voyage":
            return VoyageEmbedder(model=model or "voyage-3.5", api_key=api_key, base_url=base_url,
                                  client=self.http_factory())
        if provider in ("openai", "openai_compatible"):
            return OpenAICompatEmbedder(base_url=base_url or "https://api.openai.com/v1", model=model,
                                        api_key=api_key, client=self.http_factory(), provider=provider)
        if provider == "local":
            return LocalEmbedder(model)
        return HashingEmbedder()

    async def for_user(self, s: AsyncSession, user_id: str) -> UserModels:
        """The models one person's runs use: their own profiles where set, the server's defaults otherwise, with
        fallbacks in order."""
        repo = LlmProfileRepo(s, user_id)
        main_row, small_row, emb_row = (await repo.default_for("main"), await repo.default_for("small"),
                                        await repo.default_for("embedding"))
        main = self._chat_from_row(main_row) if main_row else self._default_chat(small=False)
        small = self._chat_from_row(small_row) if small_row else self._default_chat(small=True)
        # the user's other chat profiles back up the defaults, in the order they were added
        backups = [self._chat_from_row(r) for r in await repo.list()
                   if r.role in ("main", "small") and r.id not in {getattr(main_row, "id", None), getattr(small_row, "id", None)}]
        llm: LLM | None = RoleLLM(main, small, backups) if main else None
        if self.llm_override is not None:
            llm = self.llm_override(user_id)
        if emb_row:
            key = self.cipher.decrypt(emb_row.api_key_enc) if emb_row.api_key_enc else ""
            embedder = self._embedder_from(emb_row.provider, emb_row.model, key, emb_row.base_url)
        else:
            st = self.settings
            embedder = self._embedder_from(st.default_embedding_provider or "hashing", st.default_embedding_model,
                                           st.default_embedding_api_key, st.default_embedding_base_url)
        return UserModels(llm=llm, embedder=embedder)

    async def test_profile(self, s: AsyncSession, user_id: str, profile_id: str) -> dict[str, Any]:
        """Call a profile's model once: does it answer, and can it give structured output? JSON mode is saved if it
        can't use tools."""
        row = await LlmProfileRepo(s, user_id).get(profile_id)
        try:
            if row.role == "embedding":
                key = self.cipher.decrypt(row.api_key_enc) if row.api_key_enc else ""
                vec = (await self._embedder_from(row.provider, row.model, key, row.base_url).embed(["hello"]))[0]
                return {"ok": True, "dimensions": len(vec)}
            ping: dict[str, Any] = {"system": "Reply with ok=true.", "user": "ping", "purpose": "ping",
                    "schema": {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}}
            t0 = time.time()
            try:
                provider = self._chat_from_row(row)
                out = await provider.json(**ping)
                if provider.tools_unsupported:                  # worked only after falling back to JSON
                    row.structured_mode = "json"
            except LLMError:
                if row.provider not in ("openai", "openai_compatible", "vertex") or row.structured_mode == "json":
                    raise
                row.structured_mode = "json"                    # probe: no tool calling, so use JSON mode
                out = await self._chat_from_row(row).json(**ping)
            return {"ok": bool(out.get("ok")), "structured_mode": row.structured_mode,
                    "latency_ms": round((time.time() - t0) * 1000)}
        except (LLMError, Exception) as e:  # surface any provider failure to the user
            return {"ok": False, "error": str(e)[:300]}

    async def delete_profile(self, s: AsyncSession, user_id: str, profile_id: str) -> None:
        """Remove one of this person's model profiles."""
        try:
            await LlmProfileRepo(s, user_id).delete(profile_id)
        except NotFound:
            raise

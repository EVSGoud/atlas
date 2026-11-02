"""Bring-your-own-model providers, implemented directly over HTTP (no vendor SDKs):

- anthropic           Messages API (api.anthropic.com or a compatible proxy); the fixed system prompt is
                      marked for prompt caching
- openai              Chat Completions on api.openai.com
- openai_compatible   any server speaking the Chat Completions API: Groq, Mistral, DeepSeek, Together,
                      Fireworks, xAI, OpenRouter, LiteLLM, Azure OpenAI, Bedrock's OpenAI endpoint,
                      LM Studio, llama.cpp, vLLM, Jan, …
- ollama              Ollama's own /api/chat with JSON-schema structured output (better than its
                      OpenAI shim for local models), plus model management in services/llm_onboarding
- gemini              Google AI Studio's generateContent with JSON output (key from aistudio.google.com)
- vertex              Vertex AI's OpenAI-compatible endpoint, signed in with a service-account JSON key:
                      Atlas signs a JWT, exchanges it for a 1-hour access token and renews it as needed

Structured output: `tools` mode forces a single tool whose input schema is the requested
schema (most reliable); `json` mode asks for a bare JSON object (for models without tool support).
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from atlas.infra.llm.base import LLMError, check_required, parse_json_text

DEFAULT_BASE = {"anthropic": "https://api.anthropic.com", "openai": "https://api.openai.com/v1",
                "ollama": "http://localhost:11434", "gemini": "https://generativelanguage.googleapis.com"}
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}
OPENAI_SHAPED = {"openai", "openai_compatible", "vertex"}


@dataclass
class ModelConfig:
    provider: str                          # anthropic | openai | openai_compatible | ollama | gemini | vertex
    model: str
    api_key: str = ""                      # vertex: the service-account JSON key
    base_url: str = ""
    structured_mode: str = "tools"         # tools | json
    extra_headers: dict[str, str] = field(default_factory=dict)
    max_tokens: int = 4096
    timeout_s: float = 90.0

    @property
    def url(self) -> str:
        base = (self.base_url or DEFAULT_BASE.get(self.provider, "")).rstrip("/")
        if not base:
            raise LLMError(f"{self.provider} needs a base_url")
        return base

    def headers(self) -> dict[str, str]:
        h = {k: v.replace("{api_key}", self.api_key) for k, v in self.extra_headers.items()}
        if self.provider == "anthropic":
            h.setdefault("x-api-key", self.api_key)
            h.setdefault("anthropic-version", "2023-06-01")
        elif self.provider == "gemini":
            h.setdefault("x-goog-api-key", self.api_key)
        elif self.provider in ("ollama", "vertex"):
            pass                                            # ollama: none; vertex: a minted access token
        elif self.api_key and not any(k.lower() in ("api-key", "authorization") for k in h):
            h["Authorization"] = f"Bearer {self.api_key}"
        return h


class ServiceAccountToken:
    """Google service-account sign-in (OAuth 2.0 JWT bearer grant), cached until near expiry."""

    SCOPE = "https://www.googleapis.com/auth/cloud-platform"

    def __init__(self, key_json: str, client: httpx.AsyncClient) -> None:
        try:
            self.key = json.loads(key_json)
            self.key["client_email"], self.key["private_key"]   # noqa: B018  required fields
        except (ValueError, KeyError, TypeError) as e:
            raise LLMError("Vertex needs a service-account JSON key (with client_email and private_key)", 400) from e
        self.client = client
        self.token, self.expires = "", 0.0

    async def get(self) -> str:
        if self.token and time.time() < self.expires - 120:
            return self.token
        import jwt
        now = int(time.time())
        token_uri = self.key.get("token_uri", "https://oauth2.googleapis.com/token")
        assertion = jwt.encode({"iss": self.key["client_email"], "scope": self.SCOPE, "aud": token_uri,
                                "iat": now, "exp": now + 3600}, self.key["private_key"], algorithm="RS256",
                               headers={"kid": self.key.get("private_key_id", "")})
        r = await self.client.post(token_uri, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                                    "assertion": assertion})
        if r.status_code >= 400:
            raise LLMError(f"Google rejected the service account: {r.text[:200]}", r.status_code)
        body = r.json()
        self.token, self.expires = str(body["access_token"]), time.time() + float(body.get("expires_in", 3600))
        return self.token


class ChatProvider:
    """One configured model. `json()` returns a schema-checked dict."""

    def __init__(self, cfg: ModelConfig, client: httpx.AsyncClient | None = None, retry_delay: float = 1.0) -> None:
        self.cfg = cfg
        self.client = client or httpx.AsyncClient(timeout=cfg.timeout_s)
        self.retry_delay = retry_delay
        self._sa = ServiceAccountToken(cfg.api_key, self.client) if cfg.provider == "vertex" else None
        self.tools_unsupported = False

    async def json(self, *, system: str, user: str, schema: dict[str, Any], purpose: str = "respond") -> dict[str, Any]:
        p = self.cfg.provider
        if p == "anthropic":
            out = await self._anthropic(system, user, schema, purpose)
        elif p == "ollama":
            out = await self._ollama(system, user, schema)
        elif p == "gemini":
            out = await self._gemini(system, user, schema)
        elif self.cfg.structured_mode == "json":
            out = await self._openai_json(system, user, schema)
        else:
            try:
                out = await self._openai_tools(system, user, schema, purpose)
            except LLMError as e:
                if e.status not in (400, 404, 422, 501):
                    raise
                out = await self._openai_json(system, user, schema)   # server lacks tool calling
                self.tools_unsupported = True                         # setup saves json mode so later calls skip the retry
        check_required(out, schema)
        return out

    # ------------------------------------------------------------ transports
    async def _headers(self) -> dict[str, str]:
        h = self.cfg.headers()
        if self._sa is not None:
            h["Authorization"] = f"Bearer {await self._sa.get()}"
        return h

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = self.cfg.url + path
        for attempt in range(3):
            try:
                r = await self.client.post(url, json=body, headers=await self._headers())
            except httpx.TimeoutException as e:
                if attempt == 2:
                    raise LLMError("model request timed out", 504) from e
                await asyncio.sleep(self.retry_delay * 2 ** attempt)
                continue
            except httpx.HTTPError as e:
                raise LLMError(f"cannot reach model endpoint: {e}", 503) from e
            if r.status_code in RETRY_STATUS and attempt < 2:
                await asyncio.sleep(self.retry_delay * 2 ** attempt)
                continue
            if r.status_code >= 400:
                raise LLMError(f"model endpoint returned {r.status_code}: {r.text[:300]}", r.status_code)
            return r.json()  # type: ignore[no-any-return]
        raise LLMError("model request failed", 503)

    async def _anthropic(self, system: str, user: str, schema: dict[str, Any], purpose: str) -> dict[str, Any]:
        tool = {"name": "respond", "description": f"Return the {purpose} result.", "input_schema": schema}
        data = await self._post("/v1/messages", {
            "model": self.cfg.model, "max_tokens": self.cfg.max_tokens,
            # the system prompt (instructions + hierarchy) repeats on every call: cache it
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
            "tools": [tool], "tool_choice": {"type": "tool", "name": "respond"},
        })
        for block in data.get("content", []):
            if block.get("type") == "tool_use":
                return dict(block["input"])
        raise LLMError("model returned no structured output")

    async def _openai_tools(self, system: str, user: str, schema: dict[str, Any], purpose: str) -> dict[str, Any]:
        data = await self._post("/chat/completions", {
            "model": self.cfg.model, "max_tokens": self.cfg.max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "tools": [{"type": "function", "function": {
                "name": "respond", "description": f"Return the {purpose} result.", "parameters": schema}}],
            "tool_choice": {"type": "function", "function": {"name": "respond"}},
        })
        msg = (data.get("choices") or [{}])[0].get("message", {})
        calls = msg.get("tool_calls") or []
        if calls:
            args = calls[0].get("function", {}).get("arguments", "{}")
            return json.loads(args) if isinstance(args, str) else dict(args)
        if msg.get("content"):                       # some servers ignore tool_choice
            return parse_json_text(msg["content"])
        raise LLMError("model returned no structured output")

    async def _openai_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        data = await self._post("/chat/completions", {
            "model": self.cfg.model, "max_tokens": self.cfg.max_tokens,
            "messages": [{"role": "system", "content": _with_schema(system, schema)}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        })
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return parse_json_text(content)

    async def _ollama(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Ollama's native chat with `format` = the JSON schema (structured outputs)."""
        data = await self._post("/api/chat", {
            "model": self.cfg.model, "stream": False, "format": schema,
            "messages": [{"role": "system", "content": _with_schema(system, schema)}, {"role": "user", "content": user}],
            "options": {"num_predict": self.cfg.max_tokens},
        })
        return parse_json_text(str((data.get("message") or {}).get("content") or ""))

    async def _gemini(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Gemini's generateContent asking for JSON; the schema goes in the instructions, which works
        across model versions (Gemini's own responseSchema accepts only a subset of JSON Schema)."""
        model = self.cfg.model.removeprefix("models/")
        data = await self._post(f"/v1beta/models/{model}:generateContent", {
            "systemInstruction": {"parts": [{"text": _with_schema(system, schema)}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": self.cfg.max_tokens},
        })
        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        text = "".join(str(p.get("text", "")) for p in parts)
        if not text:
            reason = (data.get("candidates") or [{}])[0].get("finishReason", "no text")
            raise LLMError(f"Gemini returned no output ({reason})")
        return parse_json_text(text)


def _with_schema(system: str, schema: dict[str, Any]) -> str:
    return system + "\n\nRespond with only one JSON object matching this JSON schema:\n" + json.dumps(schema)


class RoleLLM:
    """Implements the LLM protocol for one user: `main` for planning, `small` for judgment,
    repair and enrichment (falls back to main when no small model is configured). `fallbacks`
    are tried in order when a model is unreachable, rate-limited or refusing the key."""

    FAIL_OVER = {401, 403, 404, 408, 429, 500, 502, 503, 504, 529}

    def __init__(self, main: ChatProvider, small: ChatProvider | None = None,
                 fallbacks: list[ChatProvider] | None = None) -> None:
        self.main, self.small = main, small or main
        self.fallbacks = fallbacks or []
        self.calls = 0
        self.failovers: list[str] = []

    async def json(self, *, purpose: str, system: str, user: str, schema: dict[str, Any],
                   small: bool = False) -> dict[str, Any]:
        self.calls += 1
        first = self.small if small else self.main
        chain = [first] + [f for f in self.fallbacks if f is not first]
        last: LLMError | None = None
        for provider in chain:
            try:
                return await provider.json(system=system, user=user, schema=schema, purpose=purpose.split(":")[0])
            except LLMError as e:
                if e.status not in self.FAIL_OVER or provider is chain[-1]:
                    raise
                self.failovers.append(f"{provider.cfg.provider}:{provider.cfg.model} ({e.status})")
                last = e
        raise last or LLMError("no model available", 503)

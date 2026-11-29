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
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from atlas.infra.llm.base import LLMError, check_required, parse_json_text

DEFAULT_BASE = {"anthropic": "https://api.anthropic.com", "openai": "https://api.openai.com/v1",
                "ollama": "http://localhost:11434", "gemini": "https://generativelanguage.googleapis.com"}
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}
MAX_RATE_LIMIT_TRIES = 6        # a rate limit is waited out (up to ~a minute a time); other errors are tried 3 times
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
    context_tokens: int = 8192             # ollama: num_ctx (its own default, 4096, silently cuts longer prompts)
    keep_alive: str = "30m"                # ollama: keep the model loaded between calls (a reload takes seconds)
    temperature: float | None = 0.0        # ollama: 0 = the same request gets the same answer
    think: bool = False                    # ollama: let thinking models (qwen3…) reason before answering

    @property
    def url(self) -> str:
        """The provider's base address: the one configured, or the provider's default."""
        base = (self.base_url or DEFAULT_BASE.get(self.provider, "")).rstrip("/")
        if not base:
            raise LLMError(f"{self.provider} needs a base_url")
        return base

    def headers(self) -> dict[str, str]:
        """The HTTP headers for the provider: its key, its version header, and any extra headers."""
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
        """An access token from the service account, renewed shortly before it expires."""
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

    def __init__(self, cfg: ModelConfig, client: httpx.AsyncClient | None = None, retry_delay: float = 1.0,
                 max_retry_after: float = 60.0) -> None:
        self.cfg = cfg
        self.client = client or httpx.AsyncClient(timeout=cfg.timeout_s)
        self.retry_delay = retry_delay
        self.max_retry_after = max_retry_after     # the longest it will wait because a provider said "try again in…"
        self._sa = ServiceAccountToken(cfg.api_key, self.client) if cfg.provider == "vertex" else None
        self.tools_unsupported = False
        self.last_usage: dict[str, Any] = {}       # tokens in/out of the last call, when the provider says

    async def json(self, *, system: str, user: str, schema: dict[str, Any], purpose: str = "respond") -> dict[str, Any]:
        """Ask the model for a JSON answer in the schema, the provider's own way (tool calling, or JSON mode), and keep
        its token counts."""
        p = self.cfg.provider
        self.last_usage = {}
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

    def _wait(self, r: httpx.Response, attempt: int) -> float:
        """How long to wait before asking again. A provider that says when (Retry-After, in seconds or as a date) is
        believed, up to `max_retry_after`: free plans cap requests per minute, and a pause of a second or two never
        outlasts that. A rate limit with no hint waits 2, 4, 8, 16, 32 seconds; other errors 1 and 2."""
        base = self.retry_delay * 2 ** attempt * (2 if r.status_code == 429 else 1)
        hint = r.headers.get("retry-after", "").strip()
        if hint:
            try:
                secs = float(hint)
            except ValueError:
                try:
                    secs = (parsedate_to_datetime(hint) - datetime.now(UTC)).total_seconds()
                except (TypeError, ValueError):
                    secs = 0.0
            return min(max(secs, base), self.max_retry_after)
        return min(base, self.max_retry_after)

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = self.cfg.url + path
        for attempt in range(MAX_RATE_LIMIT_TRIES):
            try:
                r = await self.client.post(url, json=body, headers=await self._headers())
            except httpx.TimeoutException as e:
                if attempt == 2:
                    raise LLMError("model request timed out", 504) from e
                await asyncio.sleep(self.retry_delay * 2 ** attempt)
                continue
            except httpx.HTTPError as e:
                raise LLMError(f"cannot reach model endpoint: {e}", 503) from e
            if r.status_code in RETRY_STATUS and attempt < (MAX_RATE_LIMIT_TRIES - 1 if r.status_code == 429 else 2):
                await asyncio.sleep(self._wait(r, attempt))
                continue
            if r.status_code >= 400:
                raise LLMError(f"model endpoint returned {r.status_code}: {r.text[:300]}", r.status_code)
            data: dict[str, Any] = r.json()
            self.last_usage = _usage(data)
            return data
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

    @property
    def prompt_chars(self) -> int:
        """Roughly how much prompt this model reads in full (about 3 characters a token, room kept for the answer)."""
        if self.cfg.provider != "ollama":
            return 120_000
        return max(4_000, (self.cfg.context_tokens - min(self.cfg.max_tokens, 1024)) * 3)

    async def _ollama(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Ollama's native chat with `format` = the JSON schema (structured outputs). A prompt longer than the
        context window would be cut silently, maybe the rules at its start, so it's refused instead."""
        if (len(system) + len(user) + len(json.dumps(schema))) / 3.5 > self.cfg.context_tokens:
            raise LLMError(f"the request is longer than {self.cfg.model}'s context window "
                           f"({self.cfg.context_tokens} tokens), so part of it would be lost", 413)
        options: dict[str, Any] = {"num_predict": self.cfg.max_tokens, "num_ctx": self.cfg.context_tokens}
        if self.cfg.temperature is not None:
            options["temperature"] = self.cfg.temperature
        data = await self._post("/api/chat", {
            "model": self.cfg.model, "stream": False, "format": schema, "keep_alive": self.cfg.keep_alive,
            "think": self.cfg.think,                 # accepted (and ignored) by models that don't think
            "messages": [{"role": "system", "content": _with_schema(system, schema)}, {"role": "user", "content": user}],
            "options": options,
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


def _usage(data: dict[str, Any]) -> dict[str, Any]:
    """Tokens in and out, from whichever shape the provider uses; Ollama also says where the time went."""
    if "eval_count" in data or "prompt_eval_count" in data:                 # ollama
        ns = 1e9
        return {"in": data.get("prompt_eval_count"), "out": data.get("eval_count"),
                "load_s": round(data.get("load_duration", 0) / ns, 3),
                "read_s": round(data.get("prompt_eval_duration", 0) / ns, 3),
                "write_s": round(data.get("eval_duration", 0) / ns, 3)}
    u = data.get("usage") or data.get("usageMetadata") or {}
    if not isinstance(u, dict):
        return {}
    tin = u.get("input_tokens", u.get("prompt_tokens", u.get("promptTokenCount")))
    tout = u.get("output_tokens", u.get("completion_tokens", u.get("candidatesTokenCount")))
    return {"in": tin, "out": tout} if tin is not None or tout is not None else {}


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
        self.prompt_chars = min(main.prompt_chars, self.small.prompt_chars)   # what every role can read in full
        # one entry per call: what it was for, which model, how long, tokens in/out. A run points this at its
        # own list (Run.timings["llm"]) so the numbers are saved with it.
        self.timings: list[dict[str, Any]] = []

    async def json(self, *, purpose: str, system: str, user: str, schema: dict[str, Any],
                   small: bool = False) -> dict[str, Any]:
        """Ask the main or small model; if it's down, rate-limited or refusing its key, try the fallbacks in order."""
        self.calls += 1
        first = self.small if small else self.main
        chain = [first] + [f for f in self.fallbacks if f is not first]
        last: LLMError | None = None
        for provider in chain:
            started = time.perf_counter()
            ok = False
            try:
                out = await provider.json(system=system, user=user, schema=schema, purpose=purpose.split(":")[0])
                ok = True
                return out
            except LLMError as e:
                if e.status not in self.FAIL_OVER or provider is chain[-1]:
                    raise
                self.failovers.append(f"{provider.cfg.provider}:{provider.cfg.model} ({e.status})")
                last = e
            finally:
                self.timings.append({"purpose": purpose.split(":")[0], "model": provider.cfg.model, "ok": ok,
                                     "ms": round((time.perf_counter() - started) * 1000),
                                     **(getattr(provider, "last_usage", None) or {})})
        raise last or LLMError("no model available", 503)

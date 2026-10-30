"""Bring-your-own-model providers, implemented directly over HTTP (no vendor SDKs):

- anthropic           Messages API (api.anthropic.com or a compatible proxy)
- openai              Chat Completions on api.openai.com
- openai_compatible   any server speaking the Chat Completions API: Ollama, LM Studio, vLLM,
                      llama.cpp, OpenRouter, Groq, Together, Fireworks, Azure OpenAI, Gemini's
                      OpenAI-compatible endpoint, LiteLLM proxies, …

Structured output: `tools` mode forces a single tool whose input schema is the requested
schema (most reliable); `json` mode asks for a bare JSON object (for models without tool support).
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx

from atlas.infra.llm.base import LLMError, check_required, parse_json_text

DEFAULT_BASE = {"anthropic": "https://api.anthropic.com", "openai": "https://api.openai.com/v1"}
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}


@dataclass
class ModelConfig:
    provider: str                          # anthropic | openai | openai_compatible
    model: str
    api_key: str = ""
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
        elif self.api_key and not any(k.lower() in ("api-key", "authorization") for k in h):
            h["Authorization"] = f"Bearer {self.api_key}"
        return h


class ChatProvider:
    """One configured model. `json()` returns a schema-checked dict."""

    def __init__(self, cfg: ModelConfig, client: httpx.AsyncClient | None = None, retry_delay: float = 1.0) -> None:
        self.cfg = cfg
        self.client = client or httpx.AsyncClient(timeout=cfg.timeout_s)
        self.retry_delay = retry_delay

    async def json(self, *, system: str, user: str, schema: dict[str, Any], purpose: str = "respond") -> dict[str, Any]:
        if self.cfg.provider == "anthropic":
            out = await self._anthropic(system, user, schema, purpose)
        elif self.cfg.structured_mode == "json":
            out = await self._openai_json(system, user, schema)
        else:
            try:
                out = await self._openai_tools(system, user, schema, purpose)
            except LLMError as e:
                if e.status not in (400, 404, 422, 501):
                    raise
                out = await self._openai_json(system, user, schema)   # server lacks tool calling
        check_required(out, schema)
        return out

    # ------------------------------------------------------------ transports
    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = self.cfg.url + path
        for attempt in range(3):
            try:
                r = await self.client.post(url, json=body, headers=self.cfg.headers())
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
            "model": self.cfg.model, "max_tokens": self.cfg.max_tokens, "system": system,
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
        sys2 = system + "\n\nRespond with only one JSON object matching this JSON schema:\n" + json.dumps(schema)
        data = await self._post("/chat/completions", {
            "model": self.cfg.model, "max_tokens": self.cfg.max_tokens,
            "messages": [{"role": "system", "content": sys2}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        })
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return parse_json_text(content)


class RoleLLM:
    """Implements the LLM protocol for one user: `main` for planning, `small` for judgment,
    repair and enrichment (falls back to main when no small model is configured)."""

    def __init__(self, main: ChatProvider, small: ChatProvider | None = None) -> None:
        self.main, self.small = main, small or main
        self.calls = 0

    async def json(self, *, purpose: str, system: str, user: str, schema: dict[str, Any],
                   small: bool = False) -> dict[str, Any]:
        self.calls += 1
        provider = self.small if small else self.main
        return await provider.json(system=system, user=user, schema=schema, purpose=purpose.split(":")[0])

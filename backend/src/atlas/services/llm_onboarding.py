"""Ways a user can bring a model, and the helpers that make each one a few clicks.

    presets       hosted APIs, enterprise clouds, gateways and local servers, with the base URL and
                  how the key is sent, so the user picks a name and pastes a key
    discover      which local model servers are running on this machine, and their models (local mode)
    available     the models a provider offers for a given key (from its /models endpoint)
    quick setup   create the main (and optional small) profiles from a preset and test them
    OpenRouter    "sign in with OpenRouter": OAuth PKCE that returns a key tied to the user's account

Not offered on purpose: signing in with a consumer subscription (Claude Pro/Max, ChatGPT Plus).
Anthropic's terms forbid using Claude subscription logins in third-party apps; API keys only.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import BadRequest
from atlas.infra.db.repositories import OAuthStateRepo

# kind: hosted (provider's own API) | cloud (enterprise platform) | gateway (one key, many models) | local
PRESETS: list[dict[str, Any]] = [
    {"id": "anthropic", "name": "Anthropic (Claude)", "kind": "hosted", "provider": "anthropic",
     "base_url": "https://api.anthropic.com", "needs_key": True, "signup": "https://console.anthropic.com",
     "main": "claude-sonnet-5-5", "small": "claude-haiku-5-5"},
    {"id": "openai", "name": "OpenAI", "kind": "hosted", "provider": "openai", "base_url": "https://api.openai.com/v1",
     "needs_key": True, "signup": "https://platform.openai.com/api-keys", "embedding": "text-embedding-3-small"},
    {"id": "gemini", "name": "Google Gemini (AI Studio key)", "kind": "hosted", "provider": "gemini",
     "base_url": "https://generativelanguage.googleapis.com", "needs_key": True,
     "signup": "https://aistudio.google.com/apikey"},
    {"id": "groq", "name": "Groq", "kind": "hosted", "provider": "openai_compatible",
     "base_url": "https://api.groq.com/openai/v1", "needs_key": True},
    {"id": "mistral", "name": "Mistral", "kind": "hosted", "provider": "openai_compatible",
     "base_url": "https://api.mistral.ai/v1", "needs_key": True},
    {"id": "deepseek", "name": "DeepSeek", "kind": "hosted", "provider": "openai_compatible",
     "base_url": "https://api.deepseek.com/v1", "needs_key": True},
    {"id": "together", "name": "Together AI", "kind": "hosted", "provider": "openai_compatible",
     "base_url": "https://api.together.xyz/v1", "needs_key": True},
    {"id": "fireworks", "name": "Fireworks AI", "kind": "hosted", "provider": "openai_compatible",
     "base_url": "https://api.fireworks.ai/inference/v1", "needs_key": True},
    {"id": "xai", "name": "xAI (Grok)", "kind": "hosted", "provider": "openai_compatible",
     "base_url": "https://api.x.ai/v1", "needs_key": True},
    {"id": "azure_openai", "name": "Azure OpenAI", "kind": "cloud", "provider": "openai_compatible",
     "base_url": "https://{resource}.openai.azure.com/openai/v1", "params": ["resource"], "needs_key": True,
     "key_header": "api-key", "notes": "Use your deployment name as the model."},
    {"id": "bedrock", "name": "Amazon Bedrock (API key)", "kind": "cloud", "provider": "openai_compatible",
     "base_url": "https://bedrock-runtime.{region}.amazonaws.com/openai/v1", "params": ["region"], "needs_key": True,
     "notes": "A Bedrock API key; use a Bedrock model id that supports Chat Completions."},
    {"id": "vertex", "name": "Google Vertex AI", "kind": "cloud", "provider": "vertex",
     "base_url": "https://{location}-aiplatform.googleapis.com/v1/projects/{project}/locations/{location}/endpoints/openapi",
     "params": ["project", "location"], "needs_key": True, "key_is": "service-account JSON",
     "notes": "Paste a service-account JSON key with the Vertex AI User role; Atlas signs in and renews tokens. "
              "Models look like google/<gemini model>."},
    {"id": "openrouter", "name": "OpenRouter", "kind": "gateway", "provider": "openai_compatible",
     "base_url": "https://openrouter.ai/api/v1", "needs_key": True, "sign_in": True,
     "signup": "https://openrouter.ai/keys", "main": "openrouter/auto"},
    {"id": "litellm", "name": "LiteLLM proxy", "kind": "gateway", "provider": "openai_compatible",
     "base_url": "{url}", "params": ["url"], "needs_key": False},
    {"id": "ollama", "name": "Ollama", "kind": "local", "provider": "ollama",
     "base_url": "http://localhost:11434", "needs_key": False, "port": 11434, "embedding": "nomic-embed-text",
     "notes": "Native API with JSON-schema output. Pull models from Atlas: POST /v1/models/ollama/pull."},
    {"id": "lmstudio", "name": "LM Studio", "kind": "local", "provider": "openai_compatible",
     "base_url": "http://localhost:1234/v1", "needs_key": False, "structured_mode": "json", "port": 1234},
    {"id": "llamacpp", "name": "llama.cpp server", "kind": "local", "provider": "openai_compatible",
     "base_url": "http://localhost:8080/v1", "needs_key": False, "structured_mode": "json", "port": 8080},
    {"id": "vllm", "name": "vLLM", "kind": "local", "provider": "openai_compatible",
     "base_url": "http://localhost:8000/v1", "needs_key": False, "port": 8000},
    {"id": "jan", "name": "Jan", "kind": "local", "provider": "openai_compatible",
     "base_url": "http://localhost:1337/v1", "needs_key": False, "structured_mode": "json", "port": 1337},
]
BY_ID = {p["id"]: p for p in PRESETS}
OPENROUTER_AUTH = "https://openrouter.ai/auth"
OPENROUTER_KEYS = "https://openrouter.ai/api/v1/auth/keys"


def preset(preset_id: str) -> dict[str, Any]:
    """One way to bring a model, by id. BadRequest for an unknown one."""
    if preset_id not in BY_ID:
        raise BadRequest(f"unknown preset {preset_id!r}; see GET /v1/models/presets")
    return BY_ID[preset_id]


def resolve(preset_id: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    """The profile fields a preset turns into, with {resource}/{region}/{url} filled in."""
    p = preset(preset_id)
    params = params or {}
    missing = [k for k in p.get("params", []) if not str(params.get(k, "")).strip()]
    if missing:
        raise BadRequest(f"{p['name']} needs: {', '.join(missing)}")
    base = p["base_url"].format(**{k: str(v).strip().rstrip("/") for k, v in params.items() if k != "base_url"})
    if p["kind"] == "local" and params.get("base_url"):          # e.g. Ollama on another machine on the LAN
        base = str(params["base_url"]).strip().rstrip("/")
    headers = {p["key_header"]: "{api_key}"} if p.get("key_header") else {}
    return {"provider": p["provider"], "base_url": "" if p["provider"] in ("anthropic", "openai", "gemini") else base,
            "structured_mode": p.get("structured_mode", "tools"), "extra_headers": headers, "models_url": base}


def _auth(provider: str, api_key: str, extra_headers: dict[str, str]) -> dict[str, str]:
    if provider == "anthropic":
        return {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    if provider == "gemini":
        return {"x-goog-api-key": api_key}
    if extra_headers:
        return {k: v.replace("{api_key}", api_key) for k, v in extra_headers.items()}
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


async def available_models(http: httpx.AsyncClient, preset_id: str, api_key: str = "",
                           params: dict[str, str] | None = None) -> list[str]:
    """The models a provider offers for this key, from its model list."""
    r = resolve(preset_id, params)
    if r["provider"] == "vertex":
        return []                                    # no model list on Vertex's OpenAI endpoint; see the notes
    path = {"anthropic": "/v1/models", "ollama": "/api/tags", "gemini": "/v1beta/models"}.get(r["provider"], "/models")
    url = r["models_url"].rstrip("/") + path
    try:
        resp = await http.get(url, headers=_auth(r["provider"], api_key, r["extra_headers"]), timeout=15)
    except httpx.HTTPError as e:
        raise BadRequest(f"couldn't reach {preset(preset_id)['name']}: {e}") from e
    if resp.status_code in (401, 403):
        raise BadRequest(f"{preset(preset_id)['name']} rejected the key")
    if resp.status_code >= 400:
        raise BadRequest(f"{preset(preset_id)['name']} returned {resp.status_code} for its model list")
    data = resp.json()
    if r["provider"] == "gemini":                   # only models that can generate text
        return sorted(str(m["name"]).removeprefix("models/") for m in data.get("models", [])
                      if "generateContent" in (m.get("supportedGenerationMethods") or []))
    items = (data.get("models") if r["provider"] == "ollama" else data.get("data")) if isinstance(data, dict) else data
    return sorted({str(m.get("id") or m.get("name")) for m in (items or []) if isinstance(m, dict)})


async def discover_local(http: httpx.AsyncClient, host: str = "127.0.0.1", probe_s: float = 0.8,
                         ports: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """Which local model servers answer on their default ports (or `ports` overrides), and what they serve."""
    async def probe(p: dict[str, Any]) -> dict[str, Any] | None:
        port = (ports or {}).get(p["id"], p["port"])
        native = p["provider"] == "ollama"
        key = "name" if native else "id"
        try:
            resp = await http.get(f"http://{host}:{port}" + ("/api/tags" if native else "/v1/models"), timeout=probe_s)
            if resp.status_code != 200:
                return None
            items = resp.json().get("models" if native else "data") or []
        except (httpx.HTTPError, ValueError):
            return None
        names = sorted(str(m[key]) for m in items if isinstance(m, dict) and m.get(key))
        return {"preset": p["id"], "name": p["name"], "models": names,
                "base_url": f"http://localhost:{port}" + ("" if native else "/v1")}
    found = await asyncio.gather(*(probe(p) for p in PRESETS if p["kind"] == "local"))
    return [f for f in found if f]


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


async def openrouter_begin(s: AsyncSession, user_id: str, callback_base: str) -> str:
    """Start "sign in with OpenRouter" (PKCE): the address to send the person to."""
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    await OAuthStateRepo(s, user_id).create(state, "llm:openrouter", verifier, "")
    callback = f"{callback_base.rstrip('/')}/v1/models/openrouter/callback?state={state}"
    return f"{OPENROUTER_AUTH}?callback_url={quote(callback, safe='')}&code_challenge={_challenge(verifier)}" \
           "&code_challenge_method=S256"


async def openrouter_finish(s: AsyncSession, http: httpx.AsyncClient, state: str, code: str) -> tuple[str, str]:
    """Exchange the code for a key on the user's own OpenRouter account. Returns (user_id, key)."""
    row = await OAuthStateRepo.consume(s, state, 600)
    if row is None or row.auth_ref != "llm:openrouter":
        raise BadRequest("this OpenRouter sign-in has expired or was already used")
    try:
        resp = await http.post(OPENROUTER_KEYS, json={"code": code, "code_verifier": row.verifier,
                                                      "code_challenge_method": "S256"}, timeout=20)
    except httpx.HTTPError as e:
        raise BadRequest(f"couldn't reach OpenRouter: {e}") from e
    key = resp.json().get("key") if resp.status_code < 400 else None
    if not key:
        raise BadRequest("OpenRouter didn't return a key; sign in to OpenRouter and try again")
    return row.user_id, str(key)


# ---------------------------------------------------------------- Ollama model management
async def ollama_models(http: httpx.AsyncClient, base: str = "http://localhost:11434") -> dict[str, Any]:
    """Installed models (name, size, family, parameters, quantization) and which are loaded now."""
    try:
        tags = (await http.get(f"{base}/api/tags", timeout=5)).json().get("models") or []
        running = (await http.get(f"{base}/api/ps", timeout=5)).json().get("models") or []
    except (httpx.HTTPError, ValueError) as e:
        raise BadRequest(f"Ollama isn't reachable at {base}: is it running? ({e})") from e
    loaded = {m.get("name") for m in running}
    return {"base_url": base, "models": [{
        "name": m.get("name"), "size_gb": round((m.get("size") or 0) / 1e9, 2),
        "family": (m.get("details") or {}).get("family"), "parameters": (m.get("details") or {}).get("parameter_size"),
        "quantization": (m.get("details") or {}).get("quantization_level"), "loaded": m.get("name") in loaded}
        for m in tags]}


async def ollama_pull(http: httpx.AsyncClient, model: str, base: str = "http://localhost:11434") -> dict[str, Any]:
    """Download a model by name (e.g. "llama3.1:8b"); waits until Ollama reports success."""
    try:
        r = await http.post(f"{base}/api/pull", json={"model": model, "stream": False}, timeout=3600)
    except httpx.HTTPError as e:
        raise BadRequest(f"Ollama pull failed: {e}") from e
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code >= 400 or body.get("status") != "success":
        raise BadRequest(f"Ollama couldn't pull {model}: {body.get('error') or r.text[:200]}")
    return {"model": model, "status": "pulled"}


async def ollama_delete(http: httpx.AsyncClient, model: str, base: str = "http://localhost:11434") -> None:
    """Remove a model from Ollama."""
    r = await http.request("DELETE", f"{base}/api/delete", json={"model": model}, timeout=60)
    if r.status_code >= 400:
        raise BadRequest(f"Ollama couldn't delete {model}: {r.text[:200]}")

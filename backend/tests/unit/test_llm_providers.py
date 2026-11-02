"""Provider adapters against each API's documented request/response shapes (no live keys here):
native Gemini, Vertex service-account sign-in, Anthropic prompt caching, Ollama native, and the
fallback chain across a user's profiles."""
import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from atlas.infra.llm.base import LLMError
from atlas.infra.llm.providers import ChatProvider, ModelConfig, RoleLLM

SCHEMA = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}


def provider(cfg: ModelConfig, handler) -> ChatProvider:
    return ChatProvider(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry_delay=0)


async def test_gemini_native_generate_content():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(url=str(req.url), key=req.headers.get("x-goog-api-key"), body=json.loads(req.content))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]})

    out = await provider(ModelConfig(provider="gemini", model="models/gemini-test", api_key="AIza-k"), handler).json(
        system="sys", user="ping", schema=SCHEMA)
    assert out == {"ok": True}
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent"
    assert seen["key"] == "AIza-k" and seen["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert "JSON schema" in seen["body"]["systemInstruction"]["parts"][0]["text"]


async def test_gemini_blocked_output_is_a_clear_error():
    blocked = provider(ModelConfig(provider="gemini", model="g", api_key="k"),
                       lambda r: httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]}))
    with pytest.raises(LLMError, match="SAFETY"):
        await blocked.json(system="s", user="u", schema=SCHEMA)


async def test_vertex_signs_in_with_a_service_account_and_reuses_the_token():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    sa = json.dumps({"type": "service_account", "client_email": "atlas@proj.iam.gserviceaccount.com",
                     "private_key": pem, "private_key_id": "kid1", "token_uri": "https://oauth2.googleapis.com/token"})
    grants, auth = [], []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "oauth2.googleapis.com":
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            claims = jwt.decode(form["assertion"], key.public_key(), algorithms=["RS256"],
                                audience="https://oauth2.googleapis.com/token")
            grants.append(claims)
            return httpx.Response(200, json={"access_token": "ya29.token", "expires_in": 3600})
        auth.append(req.headers["authorization"])
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [
            {"function": {"name": "respond", "arguments": '{"ok": true}'}}]}}]})

    base = "https://europe-west4-aiplatform.googleapis.com/v1/projects/p1/locations/europe-west4/endpoints/openapi"
    p = provider(ModelConfig(provider="vertex", model="google/gemini-x", api_key=sa, base_url=base), handler)
    assert await p.json(system="s", user="u", schema=SCHEMA) == {"ok": True}
    assert await p.json(system="s", user="u", schema=SCHEMA) == {"ok": True}
    assert len(grants) == 1 and grants[0]["iss"] == "atlas@proj.iam.gserviceaccount.com"      # token cached
    assert grants[0]["scope"] == "https://www.googleapis.com/auth/cloud-platform" and grants[0]["exp"] > time.time()
    assert auth == ["Bearer ya29.token", "Bearer ya29.token"]


def test_vertex_rejects_a_key_that_is_not_a_service_account():
    with pytest.raises(LLMError, match="service-account JSON"):
        ChatProvider(ModelConfig(provider="vertex", model="m", api_key="sk-not-json", base_url="https://x"))


async def test_anthropic_marks_the_system_prompt_for_caching():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"content": [{"type": "tool_use", "input": {"ok": True}}]})

    await provider(ModelConfig(provider="anthropic", model="claude-sonnet-5-5", api_key="k"), handler).json(
        system="fixed instructions", user="u", schema=SCHEMA)
    assert seen["system"] == [{"type": "text", "text": "fixed instructions", "cache_control": {"type": "ephemeral"}}]


async def test_ollama_native_chat_sends_the_schema_as_format():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(url=str(req.url), body=json.loads(req.content))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": '{"ok": true}'}, "done": True})

    out = await provider(ModelConfig(provider="ollama", model="llama3.1:8b"), handler).json(system="s", user="u", schema=SCHEMA)
    assert out == {"ok": True} and seen["url"] == "http://localhost:11434/api/chat"
    assert seen["body"]["format"] == SCHEMA and seen["body"]["stream"] is False


async def test_fallback_chain_moves_to_a_backup_model():
    down = provider(ModelConfig(provider="openai", model="primary", api_key="k"),
                    lambda r: httpx.Response(503, text="overloaded"))
    backup = provider(ModelConfig(provider="ollama", model="llama3.1:8b"),
                      lambda r: httpx.Response(200, json={"message": {"content": '{"ok": true}'}}))
    llm = RoleLLM(down, fallbacks=[backup])
    assert await llm.json(purpose="plan", system="s", user="u", schema=SCHEMA) == {"ok": True}
    assert llm.failovers == ["openai:primary (503)"]
    bad_request = RoleLLM(provider(ModelConfig(provider="openai", model="p", api_key="k"),
                                   lambda r: httpx.Response(422, text="bad schema")), fallbacks=[backup])
    with pytest.raises(LLMError):                     # a request error isn't hidden by switching models
        await bad_request.json(purpose="plan", system="s", user="u", schema={"type": "object", "required": ["x"]})

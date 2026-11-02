"""Bring-your-own-model providers (mocked HTTP), embeddings, encryption, outbound URL checks."""
import json
import sys

import httpx
import pytest

from atlas.core.config import Settings
from atlas.core.errors import BadRequest
from atlas.core.security import Cipher, check_outbound_url, hash_password, mask, verify_password
from atlas.infra.embeddings.providers import HashingEmbedder, OpenAICompatEmbedder
from atlas.infra.llm.base import LLMError, parse_json_text
from atlas.infra.llm.providers import ChatProvider, ModelConfig

SCHEMA = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_anthropic_forced_tool_output():
    seen = {}

    def h(req: httpx.Request):
        seen["url"], seen["headers"], seen["body"] = str(req.url), req.headers, json.loads(req.content)
        return httpx.Response(200, json={"content": [{"type": "tool_use", "name": "respond", "input": {"ok": True}}]})

    p = ChatProvider(ModelConfig(provider="anthropic", model="claude-sonnet-5-5", api_key="k"), client=client(h))
    assert await p.json(system="s", user="u", schema=SCHEMA) == {"ok": True}
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == "k" and seen["body"]["tool_choice"]["name"] == "respond"


async def test_openai_compatible_tools_then_json_fallback():
    calls = []

    def h(req: httpx.Request):
        body = json.loads(req.content)
        calls.append(body)
        if "tools" in body:                      # e.g. a local server without tool calling
            return httpx.Response(400, json={"error": "tools not supported"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "```json\n{\"ok\": true}\n```"}}]})

    p = ChatProvider(ModelConfig(provider="openai_compatible", model="llama3.1",
                                 base_url="http://localhost:11434/v1"), client=client(h), retry_delay=0)
    assert await p.json(system="s", user="u", schema=SCHEMA) == {"ok": True}
    assert "tools" in calls[0] and calls[1]["response_format"] == {"type": "json_object"}


async def test_openai_tool_call_parsing_and_azure_style_header():
    seen = {}

    def h(req: httpx.Request):
        seen["headers"] = req.headers
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [
            {"function": {"name": "respond", "arguments": "{\"ok\": false}"}}]}}]})

    cfg = ModelConfig(provider="openai_compatible", model="gpt", api_key="secret",
                      base_url="https://my.openai.azure.com/openai/deployments/gpt",
                      extra_headers={"api-key": "{api_key}"})
    assert await ChatProvider(cfg, client=client(h)).json(system="s", user="u", schema=SCHEMA) == {"ok": False}
    assert seen["headers"]["api-key"] == "secret" and "authorization" not in seen["headers"]


async def test_provider_errors_and_schema_check():
    p = ChatProvider(ModelConfig(provider="openai", model="m", api_key="k"),
                     client=client(lambda r: httpx.Response(401, json={"error": "bad key"})), retry_delay=0)
    with pytest.raises(LLMError) as e:
        await p.json(system="s", user="u", schema=SCHEMA)
    assert e.value.status == 401
    wrong = ChatProvider(ModelConfig(provider="anthropic", model="m"), client=client(
        lambda r: httpx.Response(200, json={"content": [{"type": "tool_use", "input": {"nope": 1}}]})))
    with pytest.raises(LLMError):
        await wrong.json(system="s", user="u", schema=SCHEMA)
    with pytest.raises(LLMError):
        parse_json_text("no json here")


async def test_embedders():
    h = HashingEmbedder()
    a, b, c = await h.embed(["reschedule my meeting", "move the meeting", "bake a cake"])
    dot = lambda x, y: sum(i * j for i, j in zip(x, y))  # noqa: E731
    assert dot(a, b) > dot(a, c)

    def handler(req: httpx.Request):
        n = len(json.loads(req.content)["input"])
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [float(i), 1.0]} for i in range(n)]})

    e = OpenAICompatEmbedder(base_url="http://localhost:11434/v1", model="nomic-embed-text", client=client(handler))
    assert e.space == "openai_compatible:nomic-embed-text"
    assert len(await e.embed(["a"] * 70)) == 70                     # batched


def test_cipher_passwords_mask(tmp_path):
    s = Settings(mode="local", data_dir=tmp_path)
    c = Cipher(s.encryption_key)
    token = c.encrypt("sk-123")
    assert token != "sk-123" and c.decrypt(token) == "sk-123"
    if sys.platform != "win32":                                     # Windows has no POSIX mode bits
        assert (tmp_path / "fernet.key").stat().st_mode & 0o777 == 0o600
    assert verify_password("pw-1234567890", hash_password("pw-1234567890"))
    assert not verify_password("nope", hash_password("pw-1234567890"))
    assert mask("sk-abcdefghijk") == "sk-…hijk"


def test_outbound_url_rules():
    assert check_outbound_url("http://localhost:11434/v1", allow_private=True)
    for bad in ("http://example.com", "https://localhost/x", "https://127.0.0.1/v1", "https://10.0.0.5",
                "https://169.254.169.254/latest", "https://metadata.google.internal", "ftp://x.com"):
        with pytest.raises(BadRequest):
            check_outbound_url(bad, allow_private=False)


def test_cloud_mode_requires_secrets_and_database():
    with pytest.raises(ValueError):
        Settings(mode="cloud", database_url="")
    with pytest.raises(ValueError):
        Settings(mode="cloud", database_url="postgresql+asyncpg://x/y")
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    with pytest.raises(ValueError, match="at least 32"):
        Settings(mode="cloud", database_url="postgresql+asyncpg://x/y", secret_key="short", encryption_key=key)
    with pytest.raises(ValueError, match="SMTP"):          # cloud sends verification emails
        Settings(mode="cloud", database_url="postgresql+asyncpg://x/y", secret_key="a" * 40, encryption_key=key)
    s = Settings(mode="cloud", database_url="postgresql+asyncpg://x/y", secret_key="a" * 40,
                 encryption_key=key, smtp_host="smtp.example.com")
    assert s.queue == "arq" and s.allow_private_endpoints is False
    assert s.require_email_verification and not s.first_user_admin

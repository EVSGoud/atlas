"""Bringing a model: presets, local discovery, model lists, quick setup and "sign in with OpenRouter".

A tiny real OpenAI-compatible server runs on a loopback port (like Ollama or LM Studio would), so
discovery, listing, profile creation and the connection test all go over real HTTP.
"""
import base64
import hashlib
import json
import socket
import threading
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter
from atlas.container import Container
from atlas.core.config import Settings
from atlas.services import llm_onboarding as onboard
from tests.conftest import signup


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def local_llm_app() -> FastAPI:
    app = FastAPI()

    @app.get("/v1/models")
    async def models():
        return {"object": "list", "data": [{"id": "llama3.1:8b"}, {"id": "qwen2.5:7b"}]}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        if body["model"] == "no-tools" and body.get("tools"):           # a model without tool calling
            return JSONResponse({"error": "tools are not supported by this model"}, 400)
        tool = (body.get("tools") or [{}])[0].get("function", {}).get("name", "respond")
        call = {"id": "c1", "type": "function", "function": {"name": tool, "arguments": json.dumps({"ok": True})}}
        content = json.dumps({"ok": True}) if "response_format" in body else None
        return {"choices": [{"message": {"role": "assistant", "content": content,
                                         "tool_calls": None if content else [call]}}]}

    installed = {"llama3.1:8b": 4_900_000_000, "qwen2.5:7b": 4_700_000_000}

    @app.get("/api/tags")                                               # Ollama's native API
    async def tags():
        return {"models": [{"name": n, "size": s, "details": {"family": n.split(":")[0], "parameter_size": "8B",
                                                             "quantization_level": "Q4_K_M"}} for n, s in installed.items()]}

    @app.get("/api/ps")
    async def ps():
        return {"models": [{"name": "llama3.1:8b"}]}

    @app.post("/api/chat")
    async def native_chat(request: Request):
        body = await request.json()
        assert body["stream"] is False and body["format"]["type"] == "object"   # JSON-schema structured output
        return {"model": body["model"], "message": {"role": "assistant", "content": json.dumps({"ok": True})}, "done": True}

    @app.post("/api/pull")
    async def pull(request: Request):
        name = (await request.json())["model"]
        if name.startswith("missing"):
            return JSONResponse({"error": "pull model manifest: file does not exist"}, 500)
        installed[name] = 1_000_000_000
        return {"status": "success"}

    @app.delete("/api/delete")
    async def delete(request: Request):
        installed.pop((await request.json())["model"], None)
        return {}
    return app


@pytest.fixture(scope="module")
def local_llm():
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(local_llm_app(), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield port
    server.should_exit = True
    t.join(5)


@pytest.fixture
async def world(db_url, tmp_path):
    c = Container(Settings(mode="local", single_user=False, data_dir=tmp_path, database_url=db_url, public_base_url="http://127.0.0.1"))
    await c.startup()
    app = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as http:
        me = await signup(http, "me@x.io")
        yield c, http, me
    await c.shutdown()


async def test_presets_cover_every_way_to_bring_a_model(world):
    c, http, me = world
    presets = (await http.get("/v1/models/presets", headers=me["headers"])).json()
    kinds = {p["kind"] for p in presets}
    assert kinds == {"hosted", "cloud", "gateway", "local"}
    ids = {p["id"] for p in presets}
    assert {"anthropic", "openai", "gemini", "azure_openai", "bedrock", "openrouter", "ollama", "lmstudio"} <= ids
    r = onboard.resolve("azure_openai", {"resource": "contoso"})
    assert r["base_url"] == "https://contoso.openai.azure.com/openai/v1" and r["extra_headers"] == {"api-key": "{api_key}"}
    bad = await http.post("/v1/models/available", json={"preset": "azure_openai", "api_key": "k"}, headers=me["headers"])
    assert bad.status_code == 400 and "resource" in bad.text


async def test_local_server_is_discovered_listed_and_set_up(world, local_llm):
    c, http, me = world
    found = await onboard.discover_local(c.outbound, ports={"ollama": local_llm, "lmstudio": free_port()})
    ollama = next(f for f in found if f["preset"] == "ollama")
    assert ollama["models"] == ["llama3.1:8b", "qwen2.5:7b"] and str(local_llm) in ollama["base_url"]
    assert not any(f["preset"] == "lmstudio" for f in found)                 # nothing listening there

    body = {"preset": "litellm", "params": {"url": f"http://127.0.0.1:{local_llm}/v1"}}
    listed = (await http.post("/v1/models/available", json=body, headers=me["headers"])).json()
    assert listed["models"] == ["llama3.1:8b", "qwen2.5:7b"]
    made = (await http.post("/v1/models/quick", json={**body, "main_model": "llama3.1:8b"}, headers=me["headers"])).json()
    assert made["test"]["ok"] is True, made
    profiles = (await http.get("/v1/models", headers=me["headers"])).json()
    assert [(pr["role"], pr["model"]) for pr in profiles] == [("main", "llama3.1:8b")]


async def test_ollama_native_models_pull_delete_and_chat(world, local_llm):
    c, http, me = world
    base = f"http://127.0.0.1:{local_llm}"
    listed = (await http.get("/v1/models/ollama", params={"base_url": base}, headers=me["headers"])).json()
    assert {m["name"]: m["loaded"] for m in listed["models"]} == {"llama3.1:8b": True, "qwen2.5:7b": False}
    assert listed["models"][0]["quantization"] == "Q4_K_M" and listed["models"][0]["size_gb"] == 4.9
    pulled = await http.post("/v1/models/ollama/pull", json={"model": "phi4:14b", "base_url": base}, headers=me["headers"])
    assert pulled.json() == {"model": "phi4:14b", "status": "pulled"}
    bad = await http.post("/v1/models/ollama/pull", json={"model": "missing:1b", "base_url": base}, headers=me["headers"])
    assert bad.status_code == 400 and "file does not exist" in bad.text
    assert (await http.delete("/v1/models/ollama/phi4:14b", params={"base_url": base}, headers=me["headers"])).status_code == 204
    made = (await http.post("/v1/models/quick", json={"preset": "ollama", "params": {"base_url": base},
                                                      "main_model": "llama3.1:8b"}, headers=me["headers"])).json()
    assert made["profiles"][0]["provider"] == "ollama" and made["test"]["ok"] is True, made


async def test_setup_probe_switches_models_without_tool_calling_to_json(world, local_llm):
    c, http, me = world
    body = {"preset": "litellm", "params": {"url": f"http://127.0.0.1:{local_llm}/v1"}, "main_model": "no-tools"}
    made = (await http.post("/v1/models/quick", json=body, headers=me["headers"])).json()
    assert made["test"] == {"ok": True, "structured_mode": "json", "latency_ms": made["test"]["latency_ms"]}
    assert (await http.get("/v1/models", headers=me["headers"])).json()[0]["structured_mode"] == "json"   # saved


async def test_cloud_mode_refuses_private_hosts(db_url, tmp_path):
    c = Container(Settings(mode="cloud", database_url=db_url, secret_key="k" * 32, encryption_key=_fernet(),
                           require_email_verification=False))
    app = create_app(c, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as http:
        me = await signup(http, "c@x.io")
        r = await http.post("/v1/models/available", json={"preset": "litellm", "params": {"url": "http://127.0.0.1:9/v1"}},
                            headers=me["headers"])
        assert r.status_code == 400
        assert (await http.post("/v1/models/discover", headers=me["headers"])).status_code == 400
    await c.db.dispose()


def _fernet():
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode()


async def test_sign_in_with_openrouter_creates_a_profile(world):
    c, http, me = world
    issued = {}
    fake = FastAPI()                                  # OpenRouter's documented key-exchange contract

    @fake.post("/api/v1/auth/keys")
    async def keys(request: Request):
        b = await request.json()
        expected = base64.urlsafe_b64encode(hashlib.sha256(b["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        if b["code"] != "code-1" or issued.get("challenge") != expected or b["code_challenge_method"] != "S256":
            return JSONResponse({"error": "Invalid code or code_verifier"}, 403)
        return {"key": "sk-or-user-key"}

    c.outbound = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake))
    url = (await http.get("/v1/models/openrouter/connect", headers=me["headers"])).json()["url"]
    q = parse_qs(urlparse(url).query)
    assert url.startswith("https://openrouter.ai/auth?") and q["code_challenge_method"] == ["S256"]
    issued["challenge"] = q["code_challenge"][0]
    callback = urlparse(q["callback_url"][0])          # OpenRouter appends ?code=… to our callback
    page = await http.get(f"{callback.path}?{callback.query}&code=code-1")
    assert page.status_code == 200 and "OpenRouter connected" in page.text
    prof = (await http.get("/v1/models", headers=me["headers"])).json()
    assert prof[0]["model"] == "openrouter/auto" and prof[0]["api_key"] != "sk-or-user-key"     # stored, masked
    again = await http.get(f"{callback.path}?{callback.query}&code=code-1")
    assert again.status_code == 400                    # single use

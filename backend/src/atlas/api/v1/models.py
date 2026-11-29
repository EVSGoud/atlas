"""Bring-your-own LLM and embedding profiles, plus the onboarding helpers:

    GET  /v1/models/presets              every supported way to bring a model
    POST /v1/models/discover             local model servers running on this machine (local mode)
    POST /v1/models/available            the models a provider offers for your key
    POST /v1/models/quick                create + test main (and small) profiles from a preset
    GET  /v1/models/openrouter/connect   "sign in with OpenRouter" (returns the URL to open)
    GET  /v1/models/openrouter/callback  OpenRouter sends the user back here (no Atlas login needed)
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, container, scoped
from atlas.container import Container
from atlas.core.errors import BadRequest
from atlas.core.security import check_outbound_url
from atlas.domain.models import Principal
from atlas.services import llm_onboarding as onboard

router = APIRouter(prefix="/models", tags=["models"])


class PresetBody(BaseModel):
    preset: str = Field(min_length=1, max_length=40)
    api_key: str = Field(default="", max_length=4000)
    params: dict[str, str] = Field(default_factory=dict)


class QuickBody(PresetBody):
    main_model: str = Field(default="", max_length=200)
    small_model: str = Field(default="", max_length=200)


def _check_params(c: Container, body: PresetBody) -> dict[str, Any]:
    r = onboard.resolve(body.preset, body.params)
    if body.params:                                # user-supplied hosts (Azure resource, proxy URL): no SSRF
        check_outbound_url(r["models_url"], allow_private=bool(c.settings.allow_private_endpoints))
    if onboard.preset(body.preset).get("needs_key") and not body.api_key:
        raise BadRequest(f"{onboard.preset(body.preset)['name']} needs an API key")
    return r


@router.get("/presets")
async def presets(p: Principal = Depends(scoped("settings"))) -> list[dict[str, Any]]:
    """GET /v1/models/presets: every supported way to bring a model, with what each needs."""
    return onboard.PRESETS


@router.post("/discover")
async def discover(p: Principal = Depends(scoped("settings")), c: Container = Depends(container)) -> list[dict[str, Any]]:
    """POST /v1/models/discover: find model servers running on this computer (Ollama, LM Studio…)."""
    if not c.settings.allow_private_endpoints:
        raise BadRequest("local model discovery is only available when Atlas runs on your own machine")
    return await onboard.discover_local(c.outbound)


@router.post("/available")
async def available(body: PresetBody, p: Principal = Depends(scoped("settings")),
                    c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/models/available: the models a provider offers for the given key."""
    _check_params(c, body)
    return {"preset": body.preset, "models": await onboard.available_models(c.outbound, body.preset, body.api_key, body.params)}


@router.post("/quick", status_code=201)
async def quick(body: QuickBody, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/models/quick: create and test the main (and small) model profiles from a preset in one call."""
    r = _check_params(c, body)
    pr = onboard.preset(body.preset)
    main = body.main_model or pr.get("main", "")
    if not main:
        raise BadRequest("choose a main model (POST /v1/models/available lists them)")
    made = []
    for role, model in (("main", main), ("small", body.small_model or pr.get("small", ""))):
        if model:
            made.append(await c.models.create_profile(
                s, p.user_id, name=f"{pr['name']} · {model}", provider=r["provider"], role=role, model=model,
                api_key=body.api_key, base_url=r["base_url"], structured_mode=r["structured_mode"],
                extra_headers=r["extra_headers"]))
    await s.commit()
    test = await c.models.test_profile(s, p.user_id, made[0]["id"])
    return {"profiles": made, "test": test}


class PullBody(BaseModel):
    model: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9._:/\-]+$")
    base_url: str = Field(default="http://localhost:11434", max_length=300)


def _ollama_base(c: Container, base_url: str) -> str:
    if not c.settings.allow_private_endpoints:
        raise BadRequest("Ollama management is only available when Atlas runs on your own machine or network")
    check_outbound_url(base_url, allow_private=True)
    return base_url.rstrip("/")


@router.get("/ollama")
async def ollama_list(base_url: str = Query("http://localhost:11434"), p: Principal = Depends(scoped("settings")),
                      c: Container = Depends(container)) -> dict[str, Any]:
    """GET /v1/models/ollama: the models installed in Ollama, and which are loaded."""
    return await onboard.ollama_models(c.outbound, _ollama_base(c, base_url))


@router.post("/ollama/pull")
async def ollama_pull(body: PullBody, p: Principal = Depends(scoped("settings")),
                      c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/models/ollama/pull: download a model into Ollama."""
    return await onboard.ollama_pull(c.outbound, body.model, _ollama_base(c, body.base_url))


@router.delete("/ollama/{model:path}", status_code=204)
async def ollama_delete(model: str, base_url: str = Query("http://localhost:11434"),
                        p: Principal = Depends(scoped("settings")), c: Container = Depends(container)) -> None:
    """DELETE /v1/models/ollama/{name}: remove a model from Ollama."""
    await onboard.ollama_delete(c.outbound, model, _ollama_base(c, base_url))


@router.get("/openrouter/connect")
async def openrouter_connect(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                             c: Container = Depends(container)) -> dict[str, str]:
    """GET /v1/models/openrouter/connect: the address to sign in with OpenRouter."""
    return {"url": await onboard.openrouter_begin(s, p.user_id, c.settings.public_base_url)}


@router.get("/openrouter/callback")
async def openrouter_callback(state: str = Query(""), code: str = Query(""), s: AsyncSession = DB,
                              c: Container = Depends(container)) -> HTMLResponse:
    """GET /v1/models/openrouter/callback: OpenRouter sends the browser back here with a key, which becomes a profile."""
    try:
        user_id, key = await onboard.openrouter_finish(s, c.outbound, state, code)
    except BadRequest as e:
        return HTMLResponse(f"<p>OpenRouter sign-in failed: {e.message}</p>", status_code=400)
    r = onboard.resolve("openrouter")
    await c.models.create_profile(s, user_id, name="OpenRouter · openrouter/auto", provider=r["provider"], role="main",
                                  model=onboard.preset("openrouter")["main"], api_key=key, base_url=r["base_url"])
    return HTMLResponse("<p>OpenRouter connected. Atlas will use it for planning; you can pick a specific model "
                        "in settings. You can close this tab.</p>")


class ProfileBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    provider: Literal["anthropic", "openai", "openai_compatible", "ollama", "gemini", "vertex", "voyage",
                      "hashing", "local"]
    role: Literal["main", "small", "embedding"]
    model: str = Field(default="", max_length=200)
    api_key: str = Field(default="", max_length=4000)
    base_url: str = Field(default="", max_length=500)
    structured_mode: Literal["tools", "json"] = "tools"
    extra_headers: dict[str, str] = Field(default_factory=dict)
    is_default: bool = True


@router.get("")
async def list_profiles(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                        c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/models: this person's model profiles (keys masked)."""
    return await c.models.profiles(s, p.user_id)


@router.post("", status_code=201)
async def create_profile(body: ProfileBody, p: Principal = Depends(scoped("settings")),
                         s: AsyncSession = DB, c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/models: add a model profile."""
    return await c.models.create_profile(s, p.user_id, **body.model_dump())


@router.post("/{profile_id}/test")
async def test_profile(profile_id: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                       c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/models/{id}/test: call the model once to check it answers, and can do structured output."""
    return await c.models.test_profile(s, p.user_id, profile_id)


@router.delete("/{profile_id}", status_code=204)
async def delete_profile(profile_id: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                         c: Container = Depends(container)) -> None:
    """DELETE /v1/models/{id}: remove a model profile."""
    await c.models.delete_profile(s, p.user_id, profile_id)

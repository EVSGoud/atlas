"""LLM interface. Every call returns schema-checked JSON: the model never emits free-form actions."""
from __future__ import annotations

import json
import os
from typing import Any, Callable, Protocol


class LLMError(Exception):
    pass


class LLM(Protocol):
    calls: int

    async def json(self, *, purpose: str, system: str, user: str, schema: dict[str, Any],
                   small: bool = False) -> dict[str, Any]: ...


def check_required(obj: Any, schema: dict[str, Any]) -> None:
    """Light JSON-schema check: object type, required keys, enum values. Raises LLMError."""
    if schema.get("type") == "object":
        if not isinstance(obj, dict):
            raise LLMError("expected a JSON object")
        for k in schema.get("required", []):
            if k not in obj:
                raise LLMError(f"missing required field {k!r}")
        for k, sub in (schema.get("properties") or {}).items():
            if k in obj and "enum" in sub and obj[k] not in sub["enum"]:
                raise LLMError(f"{k}={obj[k]!r} not in {sub['enum']}")


class ScriptedLLM:
    """Deterministic LLM for tests and offline demos.

    `script` maps a purpose ("plan", "judgment:n4", "repair:n5", "draft") to either a
    dict, a list of dicts (consumed in order), or a callable(system, user) -> dict.
    """

    def __init__(self, script: dict[str, Any]) -> None:
        self.script = script
        self.calls = 0
        self.log: list[dict[str, Any]] = []

    async def json(self, *, purpose: str, system: str, user: str, schema: dict[str, Any],
                   small: bool = False) -> dict[str, Any]:
        self.calls += 1
        key = purpose if purpose in self.script else purpose.split(":")[0]
        if key not in self.script:
            raise LLMError(f"no scripted response for {purpose!r}")
        resp = self.script[key]
        if isinstance(resp, list):
            resp = resp.pop(0)
        if callable(resp):
            resp = resp(system, user)
        check_required(resp, schema)
        self.log.append({"purpose": purpose, "small": small, "user": user, "response": resp})
        return resp


class AnthropicLLM:
    """Claude via the Messages API. Structured output is forced through a single tool
    whose input_schema is the requested schema."""

    def __init__(self, model: str | None = None, small_model: str | None = None,
                 client: Any = None) -> None:
        import anthropic  # optional dependency
        self.client = client or anthropic.AsyncAnthropic()
        self.model = model or os.getenv("ATLAS_MODEL", "claude-sonnet-5-5")
        self.small_model = small_model or os.getenv("ATLAS_SMALL_MODEL", "claude-haiku-5-5")
        self.calls = 0

    async def json(self, *, purpose: str, system: str, user: str, schema: dict[str, Any],
                   small: bool = False) -> dict[str, Any]:
        self.calls += 1
        tool = {"name": "respond", "description": f"Return the {purpose.split(':')[0]} result.",
                "input_schema": schema}
        msg = await self.client.messages.create(
            model=self.small_model if small else self.model, max_tokens=4096, system=system,
            messages=[{"role": "user", "content": user}],
            tools=[tool], tool_choice={"type": "tool", "name": "respond"},
        )
        for block in msg.content:
            if getattr(block, "type", "") == "tool_use":
                check_required(block.input, schema)
                return dict(block.input)
        raise LLMError("model returned no structured output")


def dumps(obj: Any) -> str:
    return json.dumps(obj, indent=1, default=str)


JsonFn = Callable[[str, str], dict[str, Any]]

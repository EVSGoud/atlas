"""LLM interface. Every call returns schema-checked JSON: the model never emits free-form actions."""
from __future__ import annotations

import json
from typing import Any, Protocol


class LLMError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class LLM(Protocol):
    calls: int

    async def json(self, *, purpose: str, system: str, user: str, schema: dict[str, Any],
                   small: bool = False) -> dict[str, Any]:
        """Ask the model, and get an answer as JSON in the given schema. `small` asks the small model, when there is one."""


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


def parse_json_text(text: str) -> dict[str, Any]:
    """Parse a model's JSON answer, tolerating ```json fences and leading prose."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t[3:]
        t = t.rsplit("```", 1)[0]
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end == -1:
        raise LLMError("model did not return JSON")
    try:
        return json.loads(t[start:end + 1])  # type: ignore[no-any-return]
    except json.JSONDecodeError as e:
        raise LLMError(f"invalid JSON from model: {e}") from e


class ScriptedLLM:
    """Deterministic LLM for tests and offline demos.

    `script` maps a purpose ("plan", "judgment:n4", "repair:n5") to a dict, a list of dicts
    (consumed in order), or a callable(system, user) -> dict.
    """

    def __init__(self, script: dict[str, Any]) -> None:
        self.script = script
        self.calls = 0
        self.log: list[dict[str, Any]] = []

    async def json(self, *, purpose: str, system: str, user: str, schema: dict[str, Any],
                   small: bool = False) -> dict[str, Any]:
        """The scripted answer for this purpose (in order, if there are several), checked against the schema."""
        self.calls += 1
        key = purpose if purpose in self.script else purpose.split(":")[0]
        if key not in self.script:
            raise LLMError(f"no scripted response for {purpose!r}")
        resp = self.script[key]
        if isinstance(resp, list):
            if not resp:               # out of answers: like a model that fails, not a crash
                raise LLMError(f"no scripted response left for {purpose!r}")
            resp = resp.pop(0)
        if callable(resp):
            resp = resp(system, user)
        check_required(resp, schema)
        self.log.append({"purpose": purpose, "small": small, "user": user, "response": resp})
        return dict(resp)


def dumps(obj: Any) -> str:
    """JSON for a prompt: indented, anything unusual written as text."""
    return json.dumps(obj, indent=1, default=str)

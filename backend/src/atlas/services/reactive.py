"""Outcome classification and the scoped reactive handler.

The handler sees one node and its downstream subtree. It returns one decision from a
fixed list of allowed actions; the executor enforces the blast radius.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from atlas.domain.guardrails.output_guard import for_model
from atlas.infra.llm.base import LLM, dumps
from atlas.infra.llm.prompts import REPAIR_SCHEMA, REPAIR_SYSTEM

TRANSIENT = {408, 429, 500, 502, 503, 504}

ALLOWED_ACTIONS = ["retry_with_args", "swap_tool", "patch_subtree", "skip_with_note", "ask_user", "escalate"]


def classify(status: int | None, ok: bool) -> str:
    if ok:
        return "ok"
    if status in TRANSIENT:
        return "transient"
    return {400: "bad_args", 422: "bad_args", 401: "auth", 403: "forbidden",
            404: "not_found", 409: "conflict"}.get(status or 0, "error")


def soft_error(data: Any) -> str | None:
    """Why a successful response is really a failure, or None. Plenty of APIs answer 200 with the error in the body."""
    if not isinstance(data, dict):
        return None
    said = str(data.get("error") or data.get("message") or "the service reported a failure")
    if data.get("ok") is False or data.get("success") is False:
        return said
    if data.get("errors") and not data.get("data"):
        return str(data["errors"])[:500]
    if data.get("error") and set(data) <= {"error", "message", "code", "status"}:
        return said
    return None


def check_postconditions(data: Any, conditions: list[str]) -> str | None:
    """Return an outcome label if a postcondition fails, else None."""
    for cond in conditions:
        kind, _, field = cond.partition(":")
        value = data.get(field) if (field and isinstance(data, dict)) else data
        if kind == "nonempty" and not value:
            return "no_result"
        if kind == "has" and (not isinstance(data, dict) or field not in data):
            return "bad_shape"
    return None


def check_expected(data: Any, expected: dict[str, Any] | None) -> str | None:
    if not expected:
        return None
    if expected.get("type") == "object":
        if not isinstance(data, dict):
            return "bad_shape"
        if any(k not in data for k in expected.get("required", [])):
            return "bad_shape"
    if expected.get("type") == "array" and not isinstance(data, list):
        return "bad_shape"
    return None


@dataclass
class RepairDecision:
    action: str
    reason: str
    args: dict[str, Any] | None = None
    capability: str | None = None
    nodes: list[dict[str, Any]] | None = None
    question: str | None = None


async def repair(llm: LLM, *, goal: str, node_id: str, intent: str, tool: str, args: dict[str, Any],
                 outcome: str, error: Any, downstream: list[str], inputs: dict[str, Any]) -> RepairDecision:
    packet = {
        "goal": goal,
        "node": {"id": node_id, "intent": intent, "tool": tool, "args": args},
        "inputs": inputs,
        "outcome": outcome,
        "downstream": downstream,
        "allowed_actions": ALLOWED_ACTIONS,
    }
    user = dumps(packet) + "\n\n" + for_model(tool, error)
    raw = await llm.json(purpose=f"repair:{node_id}", system=REPAIR_SYSTEM, user=user,
                         schema=REPAIR_SCHEMA, small=True)
    return RepairDecision(action=raw["action"], reason=raw.get("reason", ""), args=raw.get("args"),
                          capability=raw.get("capability"), nodes=raw.get("nodes"),
                          question=raw.get("question"))

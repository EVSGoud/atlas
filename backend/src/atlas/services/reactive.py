"""Outcome classification and the scoped reactive handler.

The handler sees one node and its downstream subtree. It returns one decision from a
fixed list of allowed actions; the executor enforces the blast radius.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from atlas.domain.guardrails.output_guard import fit, for_model
from atlas.infra.llm.base import LLM, dumps
from atlas.infra.llm.outputs import RepairOut, room, structured
from atlas.infra.llm.prompts import REPAIR_SCHEMA, REPAIR_SYSTEM

TRANSIENT = {408, 429, 500, 502, 503, 504}

ALLOWED_ACTIONS = ["retry_with_args", "pick", "swap_tool", "edit_plan", "replan", "patch_subtree", "skip_with_note",
                   "ask_user", "stop"]


def classify(status: int | None, ok: bool) -> str:
    """What a failed call's status means for what to do next: transient (retry), bad arguments, sign-in, forbidden, not found…"""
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


def output_problem(data: Any, expected: dict[str, Any] | None, *, strict: bool) -> str | None:
    """What's wrong with a tool's result, against the output it declared, or None. Strict for tools whose schema Atlas
    or the registrant wrote: every type, at every depth, with any declared field allowed to be empty (null) and
    extra fields allowed. Imported tools' schemas are often incomplete, so only their top level is checked."""
    if not expected:
        return None
    if not strict:
        return "the result isn't the shape the tool declared" if check_expected(data, expected) else None
    try:
        errors = sorted(Draft202012Validator(_nullable(expected)).iter_errors(data), key=lambda e: list(e.absolute_path))
    except SchemaError:
        return "the result isn't the shape the tool declared" if check_expected(data, expected) else None
    return "; ".join(f"{'.'.join(map(str, e.absolute_path)) or 'result'}: {e.message[:200]}" for e in errors[:3]) or None


def _nullable(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_nullable(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: _nullable(v) for k, v in schema.items()}
    t = out.get("type")
    if isinstance(t, str) and t != "null":
        out["type"] = [t, "null"]
    elif isinstance(t, list) and "null" not in t:
        out["type"] = [*t, "null"]
    return out


def check_expected(data: Any, expected: dict[str, Any] | None) -> str | None:
    """Whether a result has the shape the tool declared; what's wrong with it, or None."""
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
    pick: int | None = None
    options: list[str] | None = None
    edits: list[dict[str, Any]] | None = None
    calls: int = 1                # model calls it took (2 when the first answer had to be corrected)


async def repair(llm: LLM, *, node_id: str, tool: str, args: dict[str, Any], outcome: str, error: Any,
                 view_head: str = "", view: list[str] | None = None, branch: str | None = None,
                 answer: str | None = None, last: str | None = None, tools: str = "", how: str = "",
                 actions: list[str] | None = None) -> RepairDecision:
    """A rethink. The facts are plain: where it's stuck and why, how that tool is called, the tools it can use (written
    the way the planner saw its menu, so a step it writes has the right arguments), why its last decision didn't work,
    and the whole run as Atlas sees it (executor._view). Everything that came from tools (this call's arguments and
    answer, every result so far) is fenced as untrusted, redacted, and cut to what the model can read, what's nearest
    this step first."""
    packet = {
        "stuck_at": {"step": node_id, **({"item": branch} if branch else {}), "tool": tool,
                     **({"how_it_is_called": how} if how else {})},
        "outcome": outcome,
        "allowed_actions": actions or ALLOWED_ACTIONS,
        **({"last_try": last} if last else {}),
        **({"user_answered": answer} if answer else {}),
    }
    head = (dumps(packet) + ("\n\nTools you can use:\n" + tools if tools else "")
            + ("\n\nThe whole run:\n" + view_head if view_head else ""))
    data = [for_model("the arguments this call was given", args), for_model(f"what {tool} gave back", error),
            *(view or [])]
    user = head + "\n\n" + "\n".join(fit(data, room(llm, REPAIR_SYSTEM, head, json.dumps(REPAIR_SCHEMA))))
    out, calls = await structured(llm, RepairOut, purpose=f"repair:{node_id}", system=REPAIR_SYSTEM, user=user,
                                  schema=REPAIR_SCHEMA, small=True)
    return RepairDecision(action=out.action, reason=out.reason, args=out.args, capability=out.capability,
                          nodes=out.nodes, question=out.question, pick=out.pick, options=out.options,
                          edits=out.edits, calls=calls)

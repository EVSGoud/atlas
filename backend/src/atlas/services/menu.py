"""The capability menu: how the planner model sees the tools it may use.

One entry per tool, written for a small local model as much as for a frontier one:

    - check free disk space | check battery | current time
        what: Reports facts about this laptop right now: free and total disk space ...
        args: none
        returns: disk_free_gb (number): free space in GB; battery (object): ...

The model plans with one of the names on the first line (tools are bound to those names
afterwards), passes the arguments listed under `args` (* = required; "one of" lists the only
values allowed) and refers to earlier results by the fields under `returns`.

Prompt tokens are cheap next to output tokens (on a laptop GPU a 7B model reads ~10k tokens a
second but writes ~30), so entries say everything the model needs; the caps below only stop one
huge imported schema from crowding out the rest.
"""
from __future__ import annotations

import json
from typing import Any

from atlas.domain.models import ToolCard

DESC_MAX = 600
ARG_DESC_MAX = 160
MAX_ARGS = 12
MAX_ENUM = 15
MAX_RETURNS = 12
MAX_LABELS = 5


def _one_line(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def labels(card: ToolCard) -> list[str]:
    """The names the planner may use for this tool: its capabilities, or its own name in words."""
    out = [c for c in card.capabilities if c.strip()][:MAX_LABELS]
    return out or [card.name.split("__", 1)[-1].replace("_", " ")]


def _type(spec: dict[str, Any]) -> str:
    t = spec.get("type")
    if isinstance(t, list):
        t = "/".join(x for x in t if x != "null")
    if t == "array":
        items = spec.get("items") or {}
        inner = items.get("type")
        if inner == "object" and items.get("properties"):
            return "list of {" + ", ".join(list(items["properties"])[:8]) + "}"
        return f"list of {inner}" if inner else "list"
    return str(t or "any")


def _arg(name: str, spec: dict[str, Any], required: bool) -> str:
    bits = [_type(spec)]
    if spec.get("enum"):
        values = spec["enum"][:MAX_ENUM]
        bits.append("one of: " + ", ".join(json.dumps(v) for v in values) + (", …" if len(spec["enum"]) > MAX_ENUM else ""))
    if "default" in spec:
        bits.append(f"default {json.dumps(spec['default'])}")
    lo, hi = spec.get("minimum"), spec.get("maximum")
    if lo is not None or hi is not None:
        bits.append(f"{'' if lo is None else lo}..{'' if hi is None else hi}")
    if spec.get("pattern"):
        bits.append(f"must match {spec['pattern']}")
    if spec.get("format") in ("email", "url", "uri", "date"):
        bits.append(f"format {spec['format']}")
    if spec.get("examples"):
        bits.append("e.g. " + ", ".join(json.dumps(v) for v in spec["examples"][:2]))
    desc = _one_line(spec.get("description", ""), ARG_DESC_MAX)
    return f"{name}{'*' if required else ''} ({'; '.join(bits)})" + (f": {desc}" if desc else "")


def _returns(card: ToolCard) -> str:
    shape = card.binding.expected_output or {}
    if shape.get("type") == "array":
        return _type(shape)
    props = shape.get("properties") or {}
    trusted = card.source == "native"            # imported output schemas aren't scanned: names and types only
    parts = []
    for name, spec in list(props.items())[:MAX_RETURNS]:
        spec = spec if isinstance(spec, dict) else {}
        desc = _one_line(spec.get("description", ""), ARG_DESC_MAX) if trusted else ""
        parts.append(f"{name} ({_type(spec)})" + (f": {desc}" if desc else ""))
    if not parts:
        parts = [str(n) for n in (shape.get("required") or [])][:MAX_RETURNS]
    return "; ".join(parts)


def entry(card: ToolCard) -> str:
    """One tool as the planner sees it: its names, what it does, its arguments (types, allowed values, defaults), an
    example call and the fields it returns."""
    schema = card.input_schema or {}
    props: dict[str, Any] = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    lines = ["- " + " | ".join(labels(card))]
    desc = card.enriched_description or card.description
    if desc:
        lines.append("    what: " + _one_line(desc, DESC_MAX))
    shown = [n for n in props if n in required] + [n for n in props if n not in required]
    args = [_arg(n, props[n] if isinstance(props[n], dict) else {}, n in required) for n in shown[:MAX_ARGS]]
    if len(shown) > MAX_ARGS:
        args.append(f"… {len(shown) - MAX_ARGS} more optional")
    lines.append("    args: " + ("; ".join(args) if args else "none"))
    if card.input_examples:
        lines.append("    example args: " + _one_line(json.dumps(card.input_examples[0]), 300))
    returns = _returns(card)
    if returns:
        lines.append("    returns: " + returns)
    return "\n".join(lines)


def render(cards: list[ToolCard]) -> list[str]:
    """The menu entries for these tools, each tool once."""
    seen: set[str] = set()
    out = []
    for c in cards:
        if c.name not in seen:
            seen.add(c.name)
            out.append(entry(c))
    return out

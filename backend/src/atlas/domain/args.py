"""Checks a plan step's arguments against its tool's input schema, before anything runs.

Only what can be known up front: required arguments, unknown names (when the schema says
additionalProperties: false), enum values and number ranges. A value that comes from an
earlier step (${n1.field}, ${item}) is checked when it's filled in, not here. Messages are
written for the planner model, which gets them back in its fix-up turn.
"""
from __future__ import annotations

import re
from typing import Any

from atlas.domain.models import ToolCard
from atlas.domain.refs import refs_in


def check_args(card: ToolCard, args: dict[str, Any]) -> list[str]:
    """What's wrong with a step's arguments against its tool's input schema: missing, unknown, or the wrong type. []
    when they fit."""
    schema = card.input_schema or {}
    props: dict[str, Any] = schema.get("properties") or {}
    problems: list[str] = []
    for name in schema.get("required") or []:
        if name not in args:
            problems.append(f"{card.name} needs the argument {name!r}")
    if schema.get("additionalProperties") is False and props:
        unknown = [a for a in args if a not in props]
        if unknown:
            problems.append(f"{card.name} has no argument {', '.join(map(repr, unknown))} "
                            f"(its arguments are: {', '.join(props)})")
    for name, value in args.items():
        spec = props.get(name)
        if not isinstance(spec, dict) or refs_in(value):
            continue
        pattern = spec.get("pattern")
        if pattern and isinstance(value, str):
            try:
                if not re.search(pattern, value):
                    problems.append(f"{card.name}: {name!r} must match {pattern}, not {value!r}")
            except re.error:
                pass                                # a broken pattern from an import: the call-time check reports it
        allowed = spec.get("enum")
        if allowed and value not in allowed:
            problems.append(f"{card.name}: {name!r} must be one of {', '.join(map(repr, allowed))}, not {value!r}")
        number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        if number is not None and spec.get("minimum") is not None and number < spec["minimum"]:
            problems.append(f"{card.name}: {name!r} must be at least {spec['minimum']}, not {value!r}")
        if number is not None and spec.get("maximum") is not None and number > spec["maximum"]:
            problems.append(f"{card.name}: {name!r} must be at most {spec['maximum']}, not {value!r}")
    return problems

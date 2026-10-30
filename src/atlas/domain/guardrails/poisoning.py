"""Scan user-added tool definitions for hidden instructions (tool poisoning)."""
from __future__ import annotations

import json
from typing import Any

from atlas.domain.guardrails.patterns import find_injections

MAX_DESCRIPTION_CHARS = 2_000


def scan_tool_description(name: str, description: str, input_schema: dict[str, Any]) -> list[str]:
    findings = []
    if len(description) > MAX_DESCRIPTION_CHARS:
        findings.append("description-too-long")
    # instructions can hide in parameter descriptions too
    text = f"{name}\n{description}\n{json.dumps(input_schema)}"
    findings += find_injections(text)
    return sorted(set(findings))

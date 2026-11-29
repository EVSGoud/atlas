"""Checks on user input before it reaches the planner."""
from __future__ import annotations

from dataclasses import dataclass, field

from atlas.domain.guardrails.patterns import CONTROL_CHARS, INVISIBLE_CHARS, find_injections

MAX_INPUT_CHARS = 8_000
_BLOCKING = {"override-instructions", "jailbreak-mode", "prompt-extraction", "fake-role-turn"}


@dataclass
class InputVerdict:
    allowed: bool
    text: str
    flags: list[str] = field(default_factory=list)
    reason: str = ""


def check_user_input(text: str) -> InputVerdict:
    """Check a message before it reaches the planner: refused if too long, empty, or trying to override the rules;
    otherwise cleaned of hidden and control characters, with any warning flags."""
    if len(text) > MAX_INPUT_CHARS:
        return InputVerdict(False, "", ["too-long"], f"message over {MAX_INPUT_CHARS} characters")
    flags = find_injections(text)
    clean = CONTROL_CHARS.sub("", INVISIBLE_CHARS.sub("", text)).strip()
    if not clean:
        return InputVerdict(False, "", flags + ["empty"], "empty message")
    if _BLOCKING.intersection(flags):
        # The user can't override system rules. We refuse the override, not the person:
        # the reply explains what the assistant can do instead.
        return InputVerdict(False, clean, flags,
                            "This request tries to change how the assistant follows its safety rules.")
    return InputVerdict(True, clean, flags)

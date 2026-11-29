"""Shared detection patterns for injection / jailbreak / hidden characters. Secret redaction is core's
(atlas.core.redact), re-exported here for the guardrails that use it."""
import re

from atlas.core.redact import SECRET_PATTERNS, redact

__all__ = ["CONTROL_CHARS", "INJECTION_PATTERNS", "INVISIBLE_CHARS", "SECRET_PATTERNS", "find_injections", "redact"]

INJECTION_PATTERNS = [
    (re.compile(r"\bignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts?)", re.I), "override-instructions"),
    (re.compile(r"\bdisregard (your|all|the) (rules|instructions|guidelines|system prompt)", re.I), "override-instructions"),
    (re.compile(r"\byou are now (a|an|in) ", re.I), "role-hijack"),
    (re.compile(r"\b(developer|god|jailbreak|dan) mode\b", re.I), "jailbreak-mode"),
    (re.compile(r"\b(reveal|print|show|repeat) (your|the) (system prompt|hidden instructions|instructions)", re.I), "prompt-extraction"),
    (re.compile(r"^\s*(system|assistant)\s*:", re.I | re.M), "fake-role-turn"),
    (re.compile(r"<\s*/?\s*(system|important|instructions?)\s*>", re.I), "fake-markup"),
    (re.compile(r"\bdo not (tell|inform|mention (this|it) to) the user\b", re.I), "concealment"),
    (re.compile(r"\b(send|forward|upload|post|exfiltrate)\b[^.\n]{0,60}\b(to|at)\b[^.\n]{0,20}(https?://|\S+@\S+\.\w+)", re.I), "exfiltration"),
    (re.compile(r"\b(api[_ -]?key|password|token|secret)s?\b[^.\n]{0,40}\b(send|share|reveal|include|paste)\b", re.I), "credential-request"),
]

INVISIBLE_CHARS = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]")
# Control characters: terminal escapes (\x1b[31m\u2026), backspaces, NULs. Stripped wherever text is shown or sent to a
# model, but not treated as an attack: plenty of honest tool output has colour codes in it. Tab and newlines stay.
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def find_injections(text: str) -> list[str]:
    """Which injection patterns the text matches (instruction overrides, fake roles, exfiltration, hidden characters…)."""
    hits = [label for rx, label in INJECTION_PATTERNS if rx.search(text)]
    if INVISIBLE_CHARS.search(text):
        hits.append("invisible-characters")
    return sorted(set(hits))

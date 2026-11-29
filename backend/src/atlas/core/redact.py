"""Secrets taken out of text before it's logged, stored or shown: API keys, tokens, JWTs, card-like numbers.

It lives in core (not domain/guardrails) because logging needs it, and core sits below every other layer."""
import re

SECRET_PATTERNS = [
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*", re.I), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[REDACTED_NUMBER]"),
]


def redact(text: str) -> str:
    """The text with secrets replaced by placeholders: API keys, tokens, JWTs and card-like numbers."""
    for rx, repl in SECRET_PATTERNS:
        text = rx.sub(repl, text)
    return text

"""Shared detection patterns for injection / jailbreak / secrets."""
import re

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

SECRET_PATTERNS = [
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*", re.I), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[REDACTED_NUMBER]"),
]


def find_injections(text: str) -> list[str]:
    hits = [label for rx, label in INJECTION_PATTERNS if rx.search(text)]
    if INVISIBLE_CHARS.search(text):
        hits.append("invisible-characters")
    return sorted(set(hits))


def redact(text: str) -> str:
    for rx, repl in SECRET_PATTERNS:
        text = rx.sub(repl, text)
    return text

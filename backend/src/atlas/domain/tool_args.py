"""Check a tool call's arguments against the tool's JSON schema before calling it.

Harmless slips are fixed (a number or boolean sent as a string), everything else becomes a
short message that says what's wrong and how to fix it, e.g.
    "sortBy must be one of relevance, lastUpdatedDate, submittedDate (got 'date')"
so the repair step (or the model) can correct the call instead of seeing a vendor's 400.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError

_BOOL = {"true": True, "false": False, "yes": True, "no": False, "1": True, "0": False}

# Formats a tool can declare on a text argument ("format": "email"). A value that isn't one is refused before the
# plan runs, so a name like "Sam" can't be passed off as an address: it has to be looked up first.
_EMAIL = re.compile(r"[^@\s<>(),;:\"]+@[^@\s<>(),;:\"]+\.[A-Za-z]{2,}")
_URL = re.compile(r"https?://[^\s/?#]+\.[^\s/?#]+\S*|https?://localhost(:\d+)?\S*", re.I)
FORMATS = FormatChecker(formats=())
_SAY = {"email": "an email address", "uri": "an address with a scheme (https:, mailto:…)", "url": "a web address (https://…)",
        "date": "a date like 2026-03-01"}


@FORMATS.checks("email")
def _is_email(v: object) -> bool:
    return not isinstance(v, str) or _EMAIL.fullmatch(v.strip()) is not None


@FORMATS.checks("url")
def _is_url(v: object) -> bool:
    return not isinstance(v, str) or _URL.fullmatch(v.strip()) is not None


@FORMATS.checks("uri")                 # the standard format imported schemas use: any scheme (mailto:, urn:…)
def _is_uri(v: object) -> bool:
    return not isinstance(v, str) or re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]*:\S+", v.strip()) is not None


@FORMATS.checks("date")
def _is_date(v: object) -> bool:
    if not isinstance(v, str):
        return True
    try:
        date.fromisoformat(v.strip())
    except ValueError:
        return False
    return True


def _coerce(value: Any, schema: dict[str, Any]) -> Any:
    t = schema.get("type")
    if isinstance(value, str):
        v = value.strip()
        try:
            if t == "integer" and v.lstrip("-").isdigit():
                return int(v)
            if t == "number":
                return float(v)
        except ValueError:
            return value
        if t == "boolean" and v.lower() in _BOOL:
            return _BOOL[v.lower()]
    if t == "string" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)                                # an id that came back as a number from an earlier step
    if t == "array" and isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return [value]                                   # one item where a list was expected
    return value


def _where(path: list[Any]) -> str:
    return ".".join(str(p) for p in path) or "arguments"


def _message(e: Any) -> str:
    where = _where(list(e.absolute_path))
    v, kind = e.instance, e.validator
    if kind == "required":
        missing = e.message.split("'")[1] if "'" in e.message else e.message
        return f"missing {missing}" + (f" in {where}" if e.absolute_path else "")
    if kind == "enum":
        return f"{where} must be one of {', '.join(map(str, e.validator_value))} (got {v!r})"
    if kind == "type":
        want = e.validator_value if isinstance(e.validator_value, str) else " or ".join(e.validator_value)
        return f"{where} must be {want} (got {type(v).__name__} {v!r})"
    if kind in ("minimum", "exclusiveMinimum"):
        return f"{where} must be at least {e.validator_value} (got {v!r})"
    if kind in ("maximum", "exclusiveMaximum"):
        return f"{where} must be at most {e.validator_value} (got {v!r})"
    if kind in ("minLength", "maxLength", "minItems", "maxItems", "pattern"):
        return f"{where}: {e.message}"
    if kind == "format":
        return f"{where} must be {_SAY.get(e.validator_value, e.validator_value)} (got {v!r})"
    if kind == "additionalProperties":
        return f"{e.message} (remove it)"
    return f"{where}: {e.message}"


def check_args(schema: dict[str, Any], args: dict[str, Any], limit: int = 5) -> tuple[dict[str, Any], list[str]]:
    """(fixed arguments, problems). An empty problem list means the call can go ahead."""
    props = (schema or {}).get("properties") or {}
    fixed = {k: _coerce(v, props[k]) if isinstance(props.get(k), dict) else v for k, v in args.items()}
    try:
        validator = Draft202012Validator(schema or {"type": "object"}, format_checker=FORMATS)
        errors = sorted(validator.iter_errors(fixed), key=lambda e: list(e.absolute_path))
    except SchemaError:
        missing = [k for k in (schema or {}).get("required", []) if k not in fixed]   # a broken schema: basics only
        return fixed, [f"missing {k}" for k in missing]
    return fixed, [_message(e) for e in errors[:limit]]

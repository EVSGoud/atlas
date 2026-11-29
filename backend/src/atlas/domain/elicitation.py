"""A tool's question to the person, mid-call (MCP elicitation), and the person's answer.

An MCP server can stop in the middle of a tool call and ask: a small form ("how many people?") or a page to visit
("finish the payment setup at this link"). Atlas puts the question in the chat and holds the call open for a while
(Executor.elicit_wait_s); an answer in that time goes straight back to the waiting server. If none comes, the server
is told the question was cancelled, the run pauses with the question saved like any other, and once answered the
step runs again: when the server asks the same question, it gets the saved answer at once.

Everything about the question came from the server, so it's untrusted: its words are cleaned and shown as the
server's, never as Atlas's, and no model sees them or answers them. A form that asks for a password, a key or a card
number is refused: the MCP spec says servers must not ask for those in a form (they belong in a sign-in page), so one
that does is either broken or fishing. Forms are flat (the spec allows only simple fields), and small.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlparse

from atlas.domain.guardrails.output_guard import clean_text

MAX_FIELDS = 10
MAX_PER_STEP = 5                 # questions one step may ask across its runs: a server that keeps asking is stopped
SENSITIVE = re.compile(r"pass(word|phrase|code)|\bpin\b|secret|api[ _-]?key|access[ _-]?token|private[ _-]?key|"
                       r"credit[ _-]?card|card[ _-]?number|\bcvv\b|\bcvc\b|\bssn\b|social security|seed phrase|"
                       r"recovery (phrase|code)|\botp\b|one[- ]time code", re.I)
TYPES = {"string", "number", "integer", "boolean"}
_said = clean_text               # the server's words: cleaned like any text shown to the person


def read_request(params: Any, server: str) -> dict[str, Any]:
    """The server's question as Atlas shows and checks it: {"mode": "form", "message", "fields": [...]} or
    {"mode": "url", "message", "url", "host"}. One Atlas won't put to the person has "refused": why."""
    get = (lambda k: params.get(k)) if isinstance(params, dict) else (lambda k: getattr(params, k, None))
    mode = str(get("mode") or "form")
    message = _said(str(get("message") or ""), 500) or f"{server} has a question"
    q: dict[str, Any] = {"server": server, "mode": mode, "message": message}
    if mode == "url":
        url = str(get("url") or "")
        parsed = urlparse(url)
        q |= {"url": url, "host": (parsed.hostname or "").lower(), "id": str(get("elicitation_id") or "")}
        if parsed.scheme != "https" or not parsed.hostname:
            q["refused"] = "it asked you to open a link that isn't an https address"
        return q
    schema = get("requested_schema") or get("requestedSchema") or {}
    props = (schema.get("properties") if isinstance(schema, dict) else None) or {}
    required = set((schema.get("required") if isinstance(schema, dict) else None) or [])
    fields = []
    for name, spec in list(props.items())[:MAX_FIELDS + 1]:
        spec = spec if isinstance(spec, dict) else {}
        kind = str(spec.get("type") or "string")
        options = [str(o) for o in (spec.get("enum") or [])][:20]
        fields.append({"name": str(name)[:64], "title": _said(str(spec.get("title") or name), 80),
                       "description": _said(str(spec.get("description") or ""), 200), "type": kind,
                       "options": options, "required": name in required, "default": spec.get("default")})
    q["fields"] = fields
    said = " ".join([message] + [f"{f['name']} {f['title']} {f['description']}" for f in fields])
    if len(fields) > MAX_FIELDS:
        q["refused"] = f"its form has more than {MAX_FIELDS} fields"
    elif any(f["type"] not in TYPES for f in fields):
        q["refused"] = "its form has fields that aren't simple values"
    elif SENSITIVE.search(said):
        q["refused"] = ("it asked for a password, key or card number in a form; servers must use a sign-in page "
                        "for that, so Atlas doesn't pass it on")
    return q


def question_id(tool: str, q: dict[str, Any]) -> str:
    """The same question from the same tool, asked again when the step runs again, has the same id."""
    shape = [tool, q.get("mode"), q.get("message"), q.get("url"),
             [(f["name"], f["type"], f["options"]) for f in q.get("fields") or []]]
    return hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()[:16]


def _value(f: dict[str, Any], raw: Any) -> Any:
    text = str(raw).strip()
    if f["options"]:
        match = next((o for o in f["options"] if o.lower() == text.lower()), None)
        if match is None:
            raise ValueError(f"{f['title']}: pick one of {', '.join(f['options'])}")
        return match
    if f["type"] == "boolean":
        if isinstance(raw, bool):
            return raw
        if text.lower() in ("yes", "y", "true", "on", "1"):
            return True
        if text.lower() in ("no", "n", "false", "off", "0"):
            return False
        raise ValueError(f"{f['title']}: answer yes or no")
    if f["type"] in ("number", "integer"):
        try:
            n = float(text)
        except ValueError:
            raise ValueError(f"{f['title']}: give a number") from None
        if f["type"] == "integer":
            if n != int(n):
                raise ValueError(f"{f['title']}: give a whole number")
            return int(n)
        return n
    return text[:2000]


def answer_for(q: dict[str, Any], text: str = "", fields: dict[str, Any] | None = None,
               decline: bool = False) -> dict[str, Any]:
    """The person's answer as the server takes it ({"action", "content"}). A form with one field can be answered in
    words; one with more takes `fields`. Raises ValueError, in words, for an answer that doesn't fit the form."""
    if decline or q.get("refused"):
        return {"action": "decline"}
    if q.get("mode") == "url":
        return {"action": "accept"}                     # the person says they've been to the page
    given = dict(fields or {})
    form = q.get("fields") or []
    if not given and len(form) == 1 and text.strip():
        given = {form[0]["name"]: text}
    content: dict[str, Any] = {}
    for f in form:
        raw = given.get(f["name"])
        if raw is None or str(raw).strip() == "":
            if f["required"]:
                raise ValueError(f"{f['title']} is needed")
            continue
        content[f["name"]] = _value(f, raw)
    unknown = set(given) - {f["name"] for f in form}
    if unknown:
        raise ValueError(f"the form has no {', '.join(sorted(unknown))}")
    return {"action": "accept", "content": content}


def as_question(q: dict[str, Any], app: str, repeats: bool) -> str:
    """How the question reads in the chat: the server's words, marked as the server's."""
    text = f"{app} asks: {q['message']}"
    if q.get("mode") == "url":
        text += f" (it wants you to open a page at {q.get('host')})"
    if repeats:
        text += " Answering runs this step again; it may repeat anything it did before it asked."
    return text

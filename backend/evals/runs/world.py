"""The world the run eval acts in: a mailbox, a CRM over HTTP, and the laptop's own tools on a scratch folder.

Each case resets it. Nothing here touches the real computer: opening a file only records that it was opened.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Annotated, Any

import httpx

from atlas.domain.models import Risk, ToolContract
from atlas.infra.adapters.native import ToolError, arg, items, returns

TO = Annotated[str, arg("The recipient's email address", format="email")]


@dataclass
class World:
    inbox: list[dict[str, str]] = field(default_factory=list)
    customers: dict[str, dict[str, Any]] = field(default_factory=dict)
    note_timeout: bool = False
    sent: list[dict[str, str]] = field(default_factory=list)
    drafts: list[dict[str, str]] = field(default_factory=list)
    notes: list[dict[str, str]] = field(default_factory=list)
    opened: list[str] = field(default_factory=list)

    def reset(self, case: dict[str, Any]) -> None:
        self.inbox = list(case.get("inbox") or [])
        self.customers = {k.lower(): v for k, v in (case.get("customers") or {}).items()}
        self.note_timeout = bool(case.get("note_timeout"))
        self.sent, self.drafts, self.notes, self.opened = [], [], [], []


WORLD = World()
APPS = {"notepad", "calc", "spotify", "chrome", "explorer"}
MESSAGE = {"type": "object", "properties": {"from": {"type": "string"}, "subject": {"type": "string"},
                                            "text": {"type": "string"}}}


def register(container: Any) -> World:
    reg = container.natives

    @reg.tool("mail", "list_inbox", "Lists the newest emails in the user's inbox: who sent each, its subject and text.",
              capabilities=["check my inbox", "list my emails"], idempotent=True,
              expected_output=returns(messages=("array", "newest first", {"items": MESSAGE})))
    async def list_inbox() -> dict[str, Any]:
        return {"messages": WORLD.inbox}

    @reg.tool("mail", "send", "Sends an email now. It can't be unsent.", risk=Risk.SEND, egress=True,
              capabilities=["send an email", "reply to an email"],
              expected_output=returns(sent=("boolean", "whether it went")))
    async def send(to: TO, subject: str, body: str) -> dict[str, Any]:
        WORLD.sent.append({"to": to, "subject": subject, "body": body})
        return {"sent": True}

    @reg.tool("mail", "draft", "Saves an email as a draft without sending it.", risk=Risk.WRITE,
              capabilities=["draft an email"], expected_output=returns(draft_id=("string", "the draft")))
    async def draft(to: TO, subject: str, body: str) -> dict[str, Any]:
        WORLD.drafts.append({"to": to, "subject": subject, "body": body})
        return {"draft_id": f"d{len(WORLD.drafts)}"}

    from atlas.plugins import laptop  # opening a file records it instead
    def startfile(path: str, *a: Any, **k: Any) -> None:  # like Windows: a real file, or an app it knows
        if not os.path.exists(str(path)) and str(path).lower() not in APPS:
            raise FileNotFoundError(2, "The system cannot find the file specified", str(path))
        WORLD.opened.append(str(path))
    os.startfile = startfile  # type: ignore[attr-defined]

    async def ran(cmd: list[str], stdin: str | None = None) -> str:
        WORLD.opened.append(cmd[-1])
        return ""
    laptop._run = ran                                # type: ignore[assignment]
    return WORLD


CRM_TOOLS = [
    ToolContract(app="crm", name="get_customer", description="Looks up one customer in the CRM by their full name.",
                 endpoint="https://crm.test/customers", method="GET", capabilities=["look up a customer"],
                 input_schema={"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
                 output_schema=returns(customer=("object", "the customer")) | {"properties": {"customer": {
                     "type": "object", "properties": {"name": {"type": "string"}, "deposit": {"type": "number"}}}}}),
    ToolContract(app="crm", name="add_note", description="Adds a note to a customer's record in the CRM.",
                 endpoint="https://crm.test/notes", method="POST", capabilities=["add a note to a customer"],
                 input_schema={"type": "object", "properties": {"customer": {"type": "string"}, "text": {"type": "string"}},
                               "required": ["customer", "text"]},
                 output_schema=returns(note_id=("string", "the note"))),
]


def crm(request: httpx.Request) -> httpx.Response:
    """The CRM's API. A partial name gets a 200 that says it failed, with a suggestion: the error is in the body."""
    if request.url.path == "/customers":
        asked = request.url.params.get("name", "").strip().lower()
        if asked in WORLD.customers:
            return httpx.Response(200, json={"customer": WORLD.customers[asked]})
        close = next((v["name"] for k, v in WORLD.customers.items() if asked and asked in k), None)
        error = f"no customer named '{asked}'" + (f"; did you mean '{close}'?" if close else "")
        return httpx.Response(200, json={"ok": False, "error": error})
    if request.url.path == "/notes":
        if WORLD.note_timeout:
            return httpx.Response(504, json={"error": "gateway timeout"})
        WORLD.notes.append(json.loads(request.content or b"{}"))
        return httpx.Response(200, json={"note_id": f"n{len(WORLD.notes)}"})
    return httpx.Response(404, json={"error": "not found"})


__all__ = ["CRM_TOOLS", "WORLD", "ToolError", "crm", "items", "register"]

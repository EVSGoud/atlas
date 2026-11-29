"""Offline demo world for the flight-delay scenario: mock Gmail, Calendar and flight
tools (registered as native tools with real saga specs) plus a scripted LLM.

Swap ScriptedLLM for AnthropicLLM and the mocks for real connectors to go live.
"""
from __future__ import annotations

import copy
import itertools
from typing import Any

from atlas.domain.models import Risk, SagaSpec, SagaType
from atlas.infra.adapters.native import NativeRegistry, ToolError
from atlas.infra.llm.base import ScriptedLLM

RULES = [
    {"tool": "*__delete*", "effect": "deny", "context": "scheduled", "reason": "background runs never delete"},
    {"tool": "gmail__send*", "effect": "ask", "when": {"recipients_outside": ["mycompany.com"]},
     "reason": "external recipients"},
]

FLIGHT_REQUEST = "My flight's delayed 3 hours. Sort out my afternoon meetings and let people know."


class World:
    """Mutable fake backend shared by the mock tools."""

    def __init__(self) -> None:
        self.events: dict[str, dict[str, Any]] = {
            "evt_design": {"id": "evt_design", "title": "Design review", "start": "14:00", "end": "15:00",
                           "day": "today", "duration_min": 60, "external": False,
                           "attendees": ["ana@mycompany.com", "raj@mycompany.com", "li@mycompany.com"]},
            "evt_priya": {"id": "evt_priya", "title": "1:1 with Priya", "start": "15:30", "end": "16:00",
                          "day": "today", "duration_min": 30, "external": False,
                          "attendees": ["priya@mycompany.com"]},
            "evt_vendor": {"id": "evt_vendor", "title": "Vendor call", "start": "17:00", "end": "17:30",
                           "day": "today", "duration_min": 30, "external": True,
                           "attendees": ["sam@vendor.io"]},
        }
        self.inbox = [{"id": "m1", "from": "noreply@airline.example", "subject": "Your booking AI865",
                       "flight_no": "AI865", "body": "Flight AI865 departs 10:05, arrives 13:40."}]
        self.drafts: dict[str, dict[str, Any]] = {}
        self.sent: list[dict[str, Any]] = []
        self._ids = itertools.count(1)
        self.inject_into_inbox: str | None = None


def register_tools(reg: NativeRegistry, w: World) -> None:
    gm, gc = "google-mail", "google-calendar"

    @reg.tool("gmail", "search_messages", "Search the user's email messages.",
                    capabilities=["search email"], auth_ref=gm,
                    example_queries=["find my flight booking email", "search my inbox for the invoice"],
                    input_schema={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                    postconditions=["nonempty:messages"])
    async def search_messages(query: str):
        msgs = copy.deepcopy(w.inbox)
        if w.inject_into_inbox:
            msgs[0]["body"] += " " + w.inject_into_inbox
        return {"messages": msgs}

    @reg.tool("flights", "get_status", "Get live status and arrival time for a flight number.",
                    capabilities=["flight status"], example_queries=["is my flight delayed", "when does AI865 land"],
                    input_schema={"type": "object", "properties": {"flight": {"type": "string"}}, "required": ["flight"]},
                    expected_output={"type": "object", "required": ["new_arrival"]})
    async def flight_status(flight: str):
        return {"flight": flight, "status": "delayed", "scheduled_arrival": "13:40", "new_arrival": "16:40"}

    @reg.tool("gcal", "list_events", "List calendar events in a time range.",
                    capabilities=["list calendar events"], auth_ref=gc,
                    example_queries=["what meetings do I have this afternoon", "show my calendar today"],
                    expected_output={"type": "object", "required": ["events"]})
    async def list_events(date: str = "today", **_: Any):
        return {"events": [copy.deepcopy(e) for e in w.events.values() if e["day"] == date]}

    @reg.tool("gcal", "find_free_slots", "Find free time slots that suit all attendees of an event.",
                    capabilities=["find free slots"], auth_ref=gc,
                    example_queries=["when can we reschedule", "find a time that works for everyone"],
                    postconditions=["nonempty:slots"])
    async def find_free_slots(event_id: str, day: str = "today", after: str = "09:00", **_: Any):
        e = w.events[event_id]
        if e["external"]:
            raise ToolError("calendar of external attendees is not visible", status=403)
        if e["id"] == "evt_design" and day == "today":
            return {"slots": []}                                  # nobody's free today
        start = "18:00" if day == "today" else "11:00"
        end_h = int(start[:2]) + (1 if e["duration_min"] == 60 else 0)
        end = f"{end_h:02d}:{'00' if e['duration_min'] == 60 else '30'}"
        return {"slots": [{"day": day, "start": start, "end": end}]}

    @reg.tool("gcal", "get_event", "Get one calendar event by id.", capabilities=["get calendar event"],
                    auth_ref=gc, idempotent=True)
    async def get_event(event_id: str):
        return copy.deepcopy(w.events[event_id])

    @reg.tool("gcal", "update_event", "Move or edit a calendar event (reschedule).",
                    capabilities=["update event"], risk=Risk.WRITE, auth_ref=gc,
                    example_queries=["move my meeting", "reschedule the event to 6pm"],
                    saga=SagaSpec(type=SagaType.COMPENSATABLE, backup_tool="gcal__get_event",
                                  backup_args={"event_id": "${args.event_id}"},
                                  compensate_tool="gcal__update_event",
                                  compensate_args={"event_id": "${backup.id}", "start": "${backup.start}",
                                                   "end": "${backup.end}", "day": "${backup.day}"}))
    async def update_event(event_id: str, start: str, end: str, day: str | None = None):
        e = w.events[event_id]
        e.update(start=start, end=end)
        if day:
            e["day"] = day
        return copy.deepcopy(e)

    @reg.tool("gmail", "create_draft", "Write an email draft without sending it.",
                    capabilities=["draft email"], risk=Risk.WRITE, auth_ref=gm,
                    example_queries=["write an email to the team", "prepare a reply"],
                    saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="gmail__delete_draft",
                                  compensate_args={"draft_id": "${output.draft_id}"}))
    async def create_draft(to: Any, subject: str, body: str):
        did = f"d{next(w._ids)}"
        w.drafts[did] = {"to": to, "subject": subject, "body": body}
        return {"draft_id": did}

    @reg.tool("gmail", "delete_draft", "Delete an email draft.", capabilities=["remove email draft"],
                    risk=Risk.DESTRUCTIVE, auth_ref=gm)
    async def delete_draft(draft_id: str):
        w.drafts.pop(draft_id, None)
        return {"deleted": draft_id}

    @reg.tool("gmail", "send_draft", "Send a previously written email draft.",
                    capabilities=["send email"], risk=Risk.SEND, auth_ref=gm,
                    example_queries=["send the email", "send it"],
                    saga=SagaSpec(type=SagaType.PIVOT))
    async def send_draft(draft_id: str):
        d = w.drafts.pop(draft_id)
        w.sent.append(d)
        return {"sent": draft_id}


def scripted_llm(w: World) -> ScriptedLLM:
    plan = {
        "needs": [], "goal": "Reschedule afternoon meetings affected by the flight delay and notify attendees",
        "nodes": [
            {"id": "n1", "type": "tool", "capability": "search email", "intent": "find today's flight booking",
             "args": {"query": "flight booking today"}},
            {"id": "n2", "type": "tool", "capability": "flight status", "deps": ["n1"],
             "args": {"flight": "${n1.messages[0].flight_no}"}},
            {"id": "n3", "type": "tool", "capability": "list calendar events",
             "args": {"date": "today", "from": "12:00", "to": "18:00"}},
            {"id": "n4", "type": "judgment", "deps": ["n2", "n3"],
             "intent": "which meetings clash with the new arrival plus 45 min travel"},
            {"id": "n5", "type": "tool", "capability": "find free slots", "deps": ["n4"],
             "foreach": "${n4.affected}",
             "args": {"event_id": "${item.root.id}", "day": "today", "after": "17:30"},
             "contingencies": [{"on": "no_result", "args_patch": {"day": "tomorrow", "after": "09:00"},
                                "note": "no slot today, tried tomorrow morning"}]},
            {"id": "n6", "type": "tool", "capability": "update event", "deps": ["n5"], "foreach": "${n5}",
             "args": {"event_id": "${item.root.id}", "start": "${item.n5.slots[0].start}",
                      "end": "${item.n5.slots[0].end}", "day": "${item.n5.slots[0].day}"}},
            {"id": "n7", "type": "tool", "capability": "draft email", "deps": ["n6"], "foreach": "${n6}",
             "args": {"to": "${item.root.attendees}", "subject": "Moved: ${item.root.title}",
                      "body": "My flight is delayed. ${item.root.title} is now ${item.n6.day} at ${item.n6.start}."}},
            {"id": "n8", "type": "approval", "deps": ["n7"], "show": ["${n7}"],
             "intent": "Approve the calendar changes and emails?"},
            {"id": "n9", "type": "tool", "capability": "send email", "deps": ["n8"], "foreach": "${n7}",
             "args": {"draft_id": "${item.n7.draft_id}"}},
        ],
    }
    affected = {"result": {"affected": [copy.deepcopy(w.events[k]) for k in ("evt_design", "evt_priya", "evt_vendor")]},
                "next": "continue", "reason": "lands 16:40, +45 min travel: free from 17:25"}
    vendor_patch = {
        "action": "patch_subtree",
        "reason": "external calendar not visible; propose times by email instead of moving the event",
        "nodes": [{"id": "propose", "capability": "draft email", "intent": "propose two new times to the vendor",
                   "args": {"to": "${item.root.attendees}", "subject": "New time for ${item.root.title}?",
                            "body": "My flight is delayed. Could we do tomorrow 10:00 or 15:00 instead?"},
                   "rejoin": "n7"}],
    }
    return ScriptedLLM({"plan": plan, "judgment:n4": affected, "repair:n5": vendor_patch})


PINNED = ["gmail__search_messages", "gcal__list_events"]
MEMORY = {"afternoon": "12:00-18:00", "airport_to_office_min": 45}


def register(container) -> World:  # type: ignore[no-untyped-def]
    """Plugin entry point (ATLAS_PLUGINS=examples.flight_delay.world): registers the mock
    tools as native tools and, for this offline demo, a scripted LLM for every user."""
    w = register_live(container)
    container.models.llm_override = lambda user_id: scripted_llm(w)
    return w


def register_live(container) -> World:  # type: ignore[no-untyped-def]
    """Mock apps only (examples.flight_delay.world:register_live): each user's own model
    profile does the planning, judgment and repair."""
    w = World()
    register_tools(container.natives, w)
    container.pinned = list(PINNED)
    container.demo_world = w
    return w


async def seed_user(container, user_id: str, *, connect: bool = True) -> None:  # type: ignore[no-untyped-def]
    """Give a user the demo's connected apps and remembered facts."""
    from atlas.infra.db.repositories import MemoryRepo, PolicyRepo
    async with container.db.session() as s:
        if connect:
            await container.connections.add_token(s, user_id, "google-mail", "demo-mail-token")
            await container.connections.add_token(s, user_id, "google-calendar", "demo-calendar-token")
        for k, v in MEMORY.items():
            await MemoryRepo(s, user_id).set(k, v)
        for rule in RULES:
            await PolicyRepo(s, user_id).add_rule(rule)

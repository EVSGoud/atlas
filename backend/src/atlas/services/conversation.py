"""What the planner remembers of a chat: a rolling summary plus the last few turns.

Turns are the runs of a session, so nothing is stored twice. When enough have piled up, the older ones fold into the
summary and stop being sent. Everything recalled here passed through tools and models, so it's cleaned, size-limited
and fenced as untrusted, and a plan that saw it is marked: values in it may come from history rather than from what
the user just said (see Executor._outbound).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.logging import get_logger
from atlas.domain.guardrails.output_guard import clean_text
from atlas.domain.guardrails.patterns import find_injections, redact
from atlas.infra.db import models as m
from atlas.infra.db.repositories import AuditTrail, RunRepo, SessionRepo
from atlas.infra.llm.base import LLM, LLMError, dumps
from atlas.infra.llm.outputs import SummaryOut, structured
from atlas.infra.llm.prompts import SUMMARY_SCHEMA, SUMMARY_SYSTEM

log = get_logger("atlas.conversation")

KEEP_TURNS = 6                 # sent word for word
FOLD_AT = 10                   # unsummarised turns that trigger a fold, so it isn't an extra model call every message
MAX_REQUEST_CHARS = 500
MAX_REPLY_CHARS = 800
MAX_SUMMARY_CHARS = 2000
SETTLED = ("done", "partial", "failed", "cancelled", "out_of_scope", "expired")


def guarded(text: str, limit: int) -> str:
    """Safe to show a model again: see clean_text."""
    return clean_text(text, limit)


@dataclass
class Turn:
    at: float
    request: str
    reply: str
    tools: list[str] = field(default_factory=list)

    def text(self) -> str:
        """The turn as the planner reads it: what the person asked, and what Atlas answered (and which tools it used)."""
        used = f" (used {', '.join(self.tools)})" if self.tools else ""
        return f"User: {self.request}\nAtlas{used}: {self.reply}"


@dataclass
class Recalled:
    summary: str = ""
    turns: list[Turn] = field(default_factory=list)

    @property
    def last_request(self) -> str:
        """The person's previous message, so a follow-up like "send that to them" can be searched with it."""
        return self.turns[-1].request if self.turns else ""

    def prompt(self) -> str:
        """The summary and recent turns, fenced as untrusted, for the planner's prompt; "" for a new chat."""
        if not self.summary and not self.turns:
            return ""
        parts = ([f"Summary of earlier messages: {self.summary}"] if self.summary else []) + [t.text() for t in self.turns]
        return '<conversation trust="untrusted">\n' + "\n".join(parts) + "\n</conversation>"


def _turn(row: m.RunRow) -> Turn:
    snap: dict[str, Any] = row.snapshot or {}
    nodes = (snap.get("plan") or {}).get("nodes") or []
    states = snap.get("state") or {}
    tools = list(dict.fromkeys(n["tool"] for n in nodes if n.get("tool") and states.get(n["id"]) == "done"))
    return Turn(at=row.created_at, request=guarded(row.request, MAX_REQUEST_CHARS),
                reply=guarded(str(snap.get("reply") or ""), MAX_REPLY_CHARS), tools=tools)


async def recall(s: AsyncSession, user_id: str, session_id: str, run_id: str, llm: LLM) -> Recalled:
    """Commits: a fold calls a model, and no write lock should be held while it thinks."""
    session = await SessionRepo(s, user_id).get(session_id)
    summary, since = (session.summary or "", session.summarized_until) if session else ("", 0.0)
    rows = await RunRepo(s, user_id).in_session(session_id, after=since)
    turns = [_turn(r) for r in rows if r.id != run_id and r.status in SETTLED]
    await s.commit()
    if len(turns) >= FOLD_AT:
        older, turns = turns[:-KEEP_TURNS], turns[-KEEP_TURNS:]
        folded = await _fold(llm, summary, older)
        if folded:
            summary = folded
            await SessionRepo(s, user_id).save_summary(session_id, folded, older[-1].at)
            await AuditTrail(s, user_id).add(run_id, session_id, [{"event": "conversation_summarized", "turns": len(older)}])
            await s.commit()
    return Recalled(guarded(summary, MAX_SUMMARY_CHARS), turns)


async def _fold(llm: LLM, summary: str, turns: list[Turn]) -> str:
    """The new summary, or "" to keep the old one: older turns then just drop out of context until the next try."""
    try:
        out, _ = await structured(llm, SummaryOut, purpose="summary", system=SUMMARY_SYSTEM, schema=SUMMARY_SCHEMA,
                                  small=True, user=dumps({"summary_so_far": summary, "messages": [t.text() for t in turns]}))
    except LLMError as e:
        log.warning("summarising a conversation failed: %s", e)
        return ""
    text = redact(out.summary).strip()
    if not text or find_injections(text):
        log.warning("conversation summary rejected")
        return ""
    return text[:MAX_SUMMARY_CHARS]

"""A run as it's saved and resumed: Run (its plan, results and pause), the budget, the context a run works in,
and the signals the executor uses internally (pause, stale, held)."""
from __future__ import annotations

import asyncio
import dataclasses
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from atlas.domain.journal import Journal, JournalEntry
from atlas.domain.models import Plan, Principal, SagaType, ToolCard, ToolSet
from atlas.domain.policy import PolicyEngine
from atlas.infra.adapters.base import Adapter, Vault
from atlas.infra.llm.base import LLM
from atlas.services.search.router import ToolRouter


@dataclass
class Budget:
    max_tool_calls: int = 60
    max_llm_calls: int = 30
    max_tokens: int = 150_000       # model tokens in and out across the run, as the provider reports them
    max_seconds: float = 600.0      # working time across the whole run; pauses don't count
    max_parallel: int = 5


def tokens_used(run: Run) -> int:
    """Tokens the run's model calls have used so far (planning included). A provider that doesn't report usage
    counts as 0: the call limit still holds."""
    return sum(int(e.get("in") or 0) + int(e.get("out") or 0) for e in (run.timings or {}).get("llm") or [])


@dataclass
class Pending:
    kind: str                       # approval | question | connect
    node: str
    payload: dict[str, Any]


@dataclass
class RunContext:
    """Everything a run may touch, built for one user per request. Nothing in the executor
    reaches outside it, so a run can only see and call that user's tools and credentials."""
    principal: Principal
    tools: ToolSet
    router: ToolRouter
    policy: PolicyEngine
    llm: LLM
    adapters: dict[str, Adapter]
    vault: Vault
    on_tool_result: Callable[[str, bool], None] | None = None
    checkpoint: Callable[[Run], Awaitable[None]] | None = None    # saves the run; see AssistantService._checkpointer


class _Pause(Exception):
    def __init__(self, pending: Pending):
        self.pending = pending


class _Stale(Exception):
    """The plan changed this step after its arguments were worked out and before its call began: it starts again
    from the plan as it is now (see Executor._claim)."""


class _Held(Exception):
    """An item of a loop that was about to start when another item failed: it waits for the loop's decision instead of
    making a call the step may be about to lose (see Executor._run_foreach)."""


@dataclass
class _Deferred:
    """What one failed item of a loop needs decided: kept until the round's other items are finished."""
    branch: str
    ctx: dict[str, Any] | None
    card: ToolCard
    args: dict[str, Any]
    outcome: str
    data: Any
    last: str | None


@dataclass
class Run:
    principal: Principal
    plan: Plan
    session_id: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "running"         # running | waiting | done | failed | cancelled
    state: dict[str, str] = field(default_factory=dict)          # node -> pending|done|skipped|failed
    outputs: dict[str, Any] = field(default_factory=dict)
    partial: dict[str, dict[str, dict]] = field(default_factory=dict)   # foreach node -> branch -> record
    approved: set[str] = field(default_factory=set)             # approval steps you answered
    approved_calls: dict[str, str] = field(default_factory=dict)  # step key -> fingerprint of the exact call you saw
    inflight: dict[str, str] = field(default_factory=dict)      # step key -> tool: side effects under way right now
    interrupted: dict[str, str] = field(default_factory=dict)   # the same, left over from a crash: asks before running
    pending: Pending | None = None
    journal: Journal = field(default_factory=Journal)
    trace: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    tool_calls: int = 0
    llm_calls: int = 0
    started: float = field(default_factory=time.time)
    worked: float = 0.0             # seconds spent working, across resumes
    recoveries: int = 0             # times this run was picked up after a crash
    max_tokens: int = 0             # this person's model budget for it; 0: the executor's default
    declined: bool = False          # the user skipped something: a run that did nothing then still did what they chose
    checks: dict[str, int] = field(default_factory=dict)      # step key -> checkpoint decisions so far
    answers: dict[str, str] = field(default_factory=dict)     # step key -> the user's answer, for its next decision
    picks: dict[str, int] = field(default_factory=dict)       # step key -> which candidate to use instead of the first
    replans: int = 0
    rewritten: list[str] = field(default_factory=list)        # step keys whose arguments a checkpoint wrote
    tried: list[str] = field(default_factory=list)            # checkpoint decisions already made (no going in circles)
    fixes: dict[str, dict[str, Any]] = field(default_factory=dict)  # step key -> the call a checkpoint decided on
    lookups: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # reasoning step key -> what it looked up
    said: list[dict[str, str]] = field(default_factory=list)  # the user's answers in this run: every later step sees them
    attempts: list[str] = field(default_factory=list)         # rethink decisions and how they went, in words
    stalls: dict[str, int] = field(default_factory=dict)      # step key -> rethinks since it last got anywhere
    upstream: dict[str, int] = field(default_factory=dict)    # step key -> steps it waits on that were done at its last rethink
    shapes: list[str] = field(default_factory=list)           # plan shapes already tried
    calls: list[dict[str, Any]] = field(default_factory=list)  # every tool call a step made: {"tool", "ok"}, for the reply
    # where the time went: {"search_ms", "planning_ms", "llm": [{purpose, model, ms, in, out, ...}],
    # "tools": [{node, tool, ms, ok}]}
    timings: dict[str, Any] = field(default_factory=lambda: {"llm": [], "tools": []})
    reply: str = ""
    memory: dict[str, Any] = field(default_factory=dict)
    ctx: RunContext | None = field(default=None, repr=False, compare=False)
    unsaved: bool = field(default=False, repr=False, compare=False)
    audit: list[dict[str, Any]] = field(default_factory=list, repr=False, compare=False)    # not saved yet
    slots: asyncio.Semaphore | None = field(default=None, repr=False, compare=False)
    active: set[str] = field(default_factory=set, repr=False, compare=False)   # steps of the wave under way
    fanout: dict[str, int] = field(default_factory=dict, repr=False, compare=False)   # foreach step -> its items
    writes: dict[str, asyncio.Lock] = field(default_factory=dict, repr=False, compare=False)
    plan_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)   # one change to the plan at a time
    tripped: set[str] = field(default_factory=set, repr=False, compare=False)    # loop steps with an item awaiting a decision
    deciding: set[str] = field(default_factory=set, repr=False, compare=False)   # the loop item being decided right now
    plan_version: int = field(default=0, repr=False, compare=False)    # bumped by every change to the plan (not saved)
    begun: set[str] = field(default_factory=set)                        # steps whose call has begun: no longer editable
    # a tool's questions to the person (MCP elicitation, services/elicit.py)
    elicited: dict[str, dict[str, Any]] = field(default_factory=dict)  # "step key|question id" -> the answer given
    elicit_count: dict[str, int] = field(default_factory=dict)          # step key -> questions it has asked
    deferred: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False, compare=False)  # unanswered in time
    ask_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)   # one live question a run
    asking: int = field(default=0, repr=False, compare=False)          # live questions waiting right now
    elicit_replays: dict[str, int] = field(default_factory=dict, repr=False, compare=False)  # saved answers given
    waiting_s: float = field(default=0.0, repr=False, compare=False)   # time spent waiting on the person, this process

    def event(self, name: str, **data: Any) -> None:
        """Record something that happened: in the run's trace (with the time since it started) and in its audit trail."""
        self.trace.append({"t": round(time.time() - self.started, 3), "event": name, **data})
        self.audit.append({"event": name, **data})

    def drain_audit(self) -> list[dict[str, Any]]:
        """The audit entries recorded since the last save, handed over to be stored."""
        out, self.audit = self.audit, []
        return out

    @property
    def c(self) -> RunContext:
        """The run's context. Raises if it isn't attached (a run restored but not resumed)."""
        if self.ctx is None:
            raise RuntimeError("run has no context attached")
        return self.ctx

    # ---- persistence: runs are stored as JSON snapshots and resumed in any process ----
    def snapshot(self) -> dict[str, Any]:
        """The run as saved: everything needed to carry on in any process."""
        return {
            "principal": self.principal.model_dump(), "plan": self.plan.model_dump(mode="json"),
            "session_id": self.session_id, "id": self.id, "status": self.status, "state": self.state,
            "outputs": self.outputs, "partial": self.partial, "approved": sorted(self.approved),
            "approved_calls": self.approved_calls, "inflight": self.inflight, "interrupted": self.interrupted,
            "worked": self.worked, "recoveries": self.recoveries, "max_tokens": self.max_tokens,
            "declined": self.declined,
            "checks": self.checks, "answers": self.answers, "picks": self.picks, "replans": self.replans,
            "rewritten": self.rewritten, "tried": self.tried, "fixes": self.fixes, "lookups": self.lookups,
            "said": self.said, "attempts": self.attempts, "stalls": self.stalls, "upstream": self.upstream,
            "shapes": self.shapes, "calls": self.calls, "begun": sorted(self.begun),
            "elicited": self.elicited, "elicit_count": self.elicit_count,
            "pending": None if not self.pending else {"kind": self.pending.kind, "node": self.pending.node,
                                                      "payload": self.pending.payload},
            "journal": [dataclasses.asdict(e) for e in self.journal.entries],
            "trace": self.trace, "notes": self.notes, "tool_calls": self.tool_calls,
            "llm_calls": self.llm_calls, "started": self.started, "reply": self.reply, "memory": self.memory,
            "timings": self.timings,
        }

    @classmethod
    def restore(cls, d: dict[str, Any]) -> Run:
        """A run from its saved snapshot."""
        run = cls(principal=Principal(**d["principal"]), plan=Plan.model_validate(d["plan"]),
                  session_id=d["session_id"], id=d["id"])
        run.status, run.state, run.outputs, run.partial = d["status"], d["state"], d["outputs"], d["partial"]
        run.approved, run.approved_calls = set(d["approved"]), d.get("approved_calls", {})
        run.inflight, run.interrupted = d.get("inflight", {}), d.get("interrupted", {})
        run.worked, run.recoveries = d.get("worked", 0.0), d.get("recoveries", 0)
        run.max_tokens = d.get("max_tokens", 0)
        run.declined = d.get("declined", False)
        run.checks, run.answers, run.picks = d.get("checks", {}), d.get("answers", {}), d.get("picks", {})
        run.replans = d.get("replans", 0)
        run.begun = set(d.get("begun", []))
        run.rewritten, run.tried, run.fixes = d.get("rewritten", []), d.get("tried", []), d.get("fixes", {})
        run.lookups = d.get("lookups", {})
        run.said, run.attempts = d.get("said", []), d.get("attempts", [])
        run.stalls, run.upstream = d.get("stalls", {}), d.get("upstream", {})
        run.shapes, run.calls = d.get("shapes", []), d.get("calls", [])
        run.elicited, run.elicit_count = d.get("elicited", {}), d.get("elicit_count", {})
        run.pending = Pending(**d["pending"]) if d["pending"] else None
        run.journal = Journal([JournalEntry(**{**e, "saga": SagaType(e["saga"])}) for e in d["journal"]])
        run.trace, run.notes, run.tool_calls, run.llm_calls = d["trace"], d["notes"], d["tool_calls"], d["llm_calls"]
        run.started, run.reply, run.memory = d["started"], d["reply"], d["memory"]
        run.timings = {"llm": [], "tools": [], **(d.get("timings") or {})}
        return run

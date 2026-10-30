"""The assistant façade: one entry point per user message.

guard input -> session cache picks the loaded tool set -> plan (DAG) -> execute
-> pause for approvals / questions / connect -> resume.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from atlas.adapters.base import Adapter, Vault
from atlas.cache.session_cache import SessionToolCache
from atlas.executor.engine import Budget, Executor, Run
from atlas.guardrails.input_guard import check_user_input
from atlas.llm.base import LLM
from atlas.models import Principal
from atlas.planner.planner import Planner, PlanningError
from atlas.policy.engine import PolicyEngine
from atlas.registry.catalog import Catalog
from atlas.router.router import ToolRouter


@dataclass
class Session:
    id: str
    user_id: str
    cache: SessionToolCache
    runs: list[str] = field(default_factory=list)


class Assistant:
    def __init__(self, *, catalog: Catalog, policy: PolicyEngine, llm: LLM, vault: Vault,
                 adapters: dict[str, Adapter], pinned: list[str] | None = None,
                 tool_budget: int = 12, budget: Budget | None = None, retry_delay: float = 0.5) -> None:
        self.catalog, self.policy, self.llm, self.vault = catalog, policy, llm, vault
        self.router = ToolRouter(catalog, policy_filter=policy.can_offer)
        self.planner = Planner(llm, self.router, catalog, policy)
        self.executor = Executor(catalog=catalog, router=self.router, policy=policy, llm=llm,
                                 adapters=adapters, vault=vault, budget=budget,
                                 retry_delay=retry_delay, on_tool_result=self._record)
        self.pinned = pinned or []
        self.tool_budget = tool_budget
        self.sessions: dict[str, Session] = {}
        self.memory: dict[str, dict[str, Any]] = {}

    # ---- sessions ----
    def session(self, user_id: str, session_id: str) -> Session:
        s = self.sessions.get(session_id)
        if s is None:
            s = Session(session_id, user_id, SessionToolCache(pinned=list(self.pinned), budget=self.tool_budget))
            self.sessions[session_id] = s
        if s.user_id != user_id:
            raise PermissionError("session belongs to another user")
        return s

    def _record(self, session_id: str | None, tool: str, ok: bool) -> None:
        if session_id and session_id in self.sessions:
            self.sessions[session_id].cache.record(tool, ok)

    # ---- entry points ----
    async def handle(self, principal: Principal, session_id: str, text: str) -> dict[str, Any]:
        verdict = check_user_input(text)
        if not verdict.allowed:
            return {"status": "refused", "reply": verdict.reason or "I can't help with that request.",
                    "flags": verdict.flags}
        s = self.session(principal.user_id, session_id)
        s.cache.next_turn()
        fresh = [c.name for c in self.router.search(principal, verdict.text, k=self.tool_budget)]
        loaded = s.cache.assemble(fresh)
        used_apps = {c.app for c in (self.catalog.get(principal.user_id, t) for t in s.cache.usage) if c}
        llm_before = self.llm.calls
        try:
            plan = await self.planner.plan(principal, verdict.text, self.memory.get(principal.user_id),
                                           loaded=loaded, boost_apps=used_apps)
        except PlanningError as e:
            return {"status": "failed", "reply": "I couldn't make a safe plan for that.", "errors": e.errors}
        run = self.executor.start(principal, plan, session_id, self.memory.get(principal.user_id))
        run.llm_calls = self.llm.calls - llm_before          # planning calls count toward the run
        s.runs.append(run.id)
        await self.executor.advance(run)
        return self.view(run, loaded=loaded)

    def get_run(self, principal: Principal, run_id: str) -> Run:
        run = self.executor.runs.get(run_id)
        if run is None or run.principal.user_id != principal.user_id:
            raise KeyError("run not found")
        return run

    async def approve(self, principal: Principal, run_id: str, **kw: Any) -> dict[str, Any]:
        run = self.get_run(principal, run_id)
        await self.executor.approve(run, **kw)
        return self.view(run)

    async def answer(self, principal: Principal, run_id: str, text: str) -> dict[str, Any]:
        verdict = check_user_input(text)
        if not verdict.allowed:
            return {"status": "refused", "reply": verdict.reason}
        run = self.get_run(principal, run_id)
        await self.executor.answer(run, verdict.text)
        return self.view(run)

    async def undo(self, principal: Principal, run_id: str) -> dict[str, Any]:
        run = self.get_run(principal, run_id)
        report = await self.executor.undo(run)
        return {"status": "undone", "report": report}

    @staticmethod
    def view(run: Run, loaded: list[str] | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "run_id": run.id, "status": run.status, "goal": run.plan.goal,
            "plan": [{"id": n.id, "type": n.type.value, "tool": n.tool, "deps": n.deps,
                      "state": run.state.get(n.id)} for n in run.plan.nodes],
            "tool_calls": run.tool_calls, "llm_calls": run.llm_calls, "notes": run.notes,
        }
        if loaded is not None:
            out["loaded_tools"] = loaded
        if run.pending:
            out["pending"] = {"kind": run.pending.kind, "node": run.pending.node, **run.pending.payload}
        if run.reply:
            out["reply"] = run.reply
        return out

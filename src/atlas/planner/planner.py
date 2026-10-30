"""Plan (LLM) -> Bind (router) -> Validate (rules), with one self-correction round."""
from __future__ import annotations

from typing import Any

from atlas.llm.base import LLM, dumps
from atlas.llm.prompts import PLAN_SCHEMA, PLANNER_SYSTEM
from atlas.models import NodeType, Plan, PlanNode, Principal
from atlas.planner.validate import validate
from atlas.policy.engine import PolicyEngine
from atlas.registry.catalog import Catalog
from atlas.router.router import ToolRouter


class PlanningError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Planner:
    def __init__(self, llm: LLM, router: ToolRouter, catalog: Catalog, policy: PolicyEngine,
                 menu_size: int = 20) -> None:
        self.llm, self.router, self.catalog, self.policy = llm, router, catalog, policy
        self.menu_size = menu_size

    def capability_menu(self, principal: Principal, request: str,
                        loaded: list[str] | None = None) -> list[str]:
        """Capabilities (not tools) the planner may use. `loaded` is the session cache's
        current tool set (pinned + warm + fresh); without it, router hits for the request."""
        if loaded is not None:
            cards = [c for c in (self.catalog.get(principal.user_id, n) for n in loaded) if c]
        else:
            cards = self.router.search(principal, request, k=self.menu_size)
        menu: list[str] = []
        for c in cards:
            for cap in (c.capabilities or [c.description]):
                if cap not in menu:
                    menu.append(cap)
        return menu[: self.menu_size * 2]

    def bind(self, principal: Principal, plan: Plan, apps_hint: set[str] | None = None) -> Plan:
        for n in plan.nodes:
            if n.type is NodeType.TOOL and not n.tool:
                card = self.router.resolve_capability(principal, n.capability, n.intent, apps_hint)
                n.tool = card.name if card else None
        return plan

    async def plan(self, principal: Principal, request: str, memory: dict[str, Any] | None = None,
                   loaded: list[str] | None = None, boost_apps: set[str] | None = None) -> Plan:
        menu = self.capability_menu(principal, request, loaded)
        prompt = (f"<user_data>\n{request}\n</user_data>\n\n"
                  f"Capability menu:\n" + "\n".join(f"- {m}" for m in menu) +
                  (f"\n\nKnown facts about the user:\n{dumps(memory)}" if memory else ""))
        errors: list[str] = []
        for attempt in range(2):
            raw = await self.llm.json(purpose="plan", system=PLANNER_SYSTEM, schema=PLAN_SCHEMA,
                                      user=prompt + (f"\n\nYour previous plan had errors, fix them:\n"
                                                     + "\n".join(errors) if errors else ""))
            plan = Plan(goal=raw["goal"], nodes=[PlanNode(**n) for n in raw["nodes"]])
            self.bind(principal, plan, boost_apps)
            errors = validate(plan, principal, self.catalog, self.policy)
            if not errors:
                return plan
        raise PlanningError(errors)

"""Plan (LLM) -> Bind (router) -> Validate (rules), with one self-correction round."""
from __future__ import annotations

from typing import Any

from atlas.domain.models import NodeType, Plan, PlanNode
from atlas.domain.validate import validate
from atlas.infra.llm.base import dumps
from atlas.infra.llm.prompts import PLAN_SCHEMA, PLANNER_SYSTEM
from atlas.services.executor import RunContext


class PlanningError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Planner:
    def __init__(self, menu_size: int = 20) -> None:
        self.menu_size = menu_size

    async def capability_menu(self, ctx: RunContext, request: str, loaded: list[str] | None = None) -> list[str]:
        """Capabilities (not tools) the planner may use: the session cache's loaded set
        (pinned + warm + fresh); without one, the router's hits for the request."""
        if loaded is not None:
            cards = [c for c in (ctx.tools.get(n) for n in loaded) if c and ctx.router.offerable(c)]
        else:
            cards = await ctx.router.search(request, k=self.menu_size)
        menu: list[str] = []
        for c in cards:
            for cap in (c.capabilities or [c.description]):
                if cap not in menu:
                    menu.append(cap)
        return menu[: self.menu_size * 2]

    async def bind(self, ctx: RunContext, plan: Plan, boost_apps: set[str] | None = None) -> Plan:
        for n in plan.nodes:
            if n.type is NodeType.TOOL and not n.tool:
                card = await ctx.router.resolve_capability(n.capability, n.intent, boost_apps)
                n.tool = card.name if card else None
        return plan

    async def plan(self, ctx: RunContext, request: str, memory: dict[str, Any] | None = None,
                   loaded: list[str] | None = None, boost_apps: set[str] | None = None) -> Plan:
        menu = await self.capability_menu(ctx, request, loaded)
        prompt = (f"<user_data>\n{request}\n</user_data>\n\n"
                  "Capability menu:\n" + "\n".join(f"- {m}" for m in menu) +
                  (f"\n\nKnown facts about the user:\n{dumps(memory)}" if memory else ""))
        errors: list[str] = []
        for _ in range(2):
            raw = await ctx.llm.json(purpose="plan", system=PLANNER_SYSTEM, schema=PLAN_SCHEMA,
                                     user=prompt + ("\n\nYour previous plan had errors, fix them:\n"
                                                    + "\n".join(errors) if errors else ""))
            plan = Plan(goal=raw["goal"], nodes=[PlanNode(**n) for n in raw["nodes"]])
            await self.bind(ctx, plan, boost_apps)
            errors = validate(plan, ctx.principal, ctx.tools, ctx.policy)
            if not errors:
                return plan
        raise PlanningError(errors)

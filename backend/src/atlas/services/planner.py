"""Plan (LLM) -> Bind (router) -> Validate (rules), with scope expansion and one self-correction round.

Scope expansion: the planner starts from a small menu (the session's loaded tools). When it reports
something missing, or names a capability that only an off-menu tool can do, the router searches the
whole registry for each gap ("need + why"), the hits join the menu, and the planner gets one more
turn. Gaps that survive that turn become an honest out-of-scope answer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from atlas.domain.models import NodeType, Plan, PlanNode, ToolCard
from atlas.domain.validate import validate
from atlas.infra.llm.base import dumps
from atlas.infra.llm.prompts import PLAN_SCHEMA, PLANNER_SYSTEM
from atlas.services.executor import RunContext

EXPAND_PER_NEED = 4          # registry hits added to the menu per gap
EXPAND_MAX = 10              # total tools one expansion may add


class PlanningError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class Gap:
    need: str
    why: str = ""
    closest: list[str] = field(default_factory=list)     # offerable capabilities nearest to the need
    blocked: list[str] = field(default_factory=list)     # tools that match but the user's policy hides


class OutOfScope(Exception):
    """Nothing in the registry can do what's asked, even after searching beyond the menu."""

    def __init__(self, gaps: list[Gap], reason: str = "", discovery: dict[str, Any] | None = None):
        super().__init__(reason or "; ".join(g.need for g in gaps))
        self.gaps, self.reason, self.discovery = gaps, reason, discovery or {}

    def reply(self) -> str:
        lines = [f"I can't do this yet: {self.reason}." if self.reason else "I can't do all of this yet."]
        for g in self.gaps:
            line = f"- No tool can {g.need}"
            if g.blocked:
                line += f" (your rules turn off {', '.join(g.blocked)})"
            if g.closest:
                line += f". Closest I can do: {'; '.join(g.closest)}"
            lines.append(line + ".")
        return "\n".join(lines)


class Planner:
    def __init__(self, menu_size: int = 20) -> None:
        self.menu_size = menu_size

    async def menu_cards(self, ctx: RunContext, request: str, loaded: list[str] | None = None) -> list[ToolCard]:
        """The tools the planner starts from: the session cache's loaded set (pinned + warm +
        fresh); without one, the router's hits for the request."""
        if loaded is not None:
            return [c for c in (ctx.tools.get(n) for n in loaded) if c and ctx.router.offerable(c)]
        return await ctx.router.search(request, k=self.menu_size)

    def capabilities(self, cards: list[ToolCard]) -> list[str]:
        menu: list[str] = []
        for c in cards:
            for cap in (c.capabilities or [c.description]):
                if cap not in menu:
                    menu.append(cap)
        return menu[: self.menu_size * 2]

    def menu(self, cards: list[ToolCard]) -> list[str]:
        """The capabilities with what the planner needs to wire steps together: arguments in, fields out."""
        known = self.capabilities(cards)
        lines: dict[str, str] = {}
        for c in cards:
            for cap in (c.capabilities or [c.description]):
                if cap in known and cap not in lines:
                    lines[cap] = cap + _signature(c)
        return list(lines.values())

    async def capability_menu(self, ctx: RunContext, request: str, loaded: list[str] | None = None) -> list[str]:
        return self.capabilities(await self.menu_cards(ctx, request, loaded))

    async def bind(self, ctx: RunContext, plan: Plan, boost_apps: set[str] | None = None,
                   within: set[str] | None = None) -> Plan:
        for n in plan.nodes:
            if n.type is NodeType.TOOL and not n.tool:
                card = await ctx.router.resolve_capability(n.capability, n.intent, boost_apps, within)
                n.tool = card.name if card else None
        return plan

    async def expand(self, ctx: RunContext, gaps: list[Gap], have: list[ToolCard]) -> list[ToolCard]:
        """Search the whole registry for each gap; return the tools to add to the menu."""
        names = {c.name for c in have}
        added: list[ToolCard] = []
        for g in gaps:
            for card in await ctx.router.search(f"{g.need}. {g.why}".strip(" ."), k=EXPAND_PER_NEED):
                if card.name not in names and len(added) < EXPAND_MAX:
                    names.add(card.name)
                    added.append(card)
        return added

    async def diagnose(self, ctx: RunContext, gaps: list[Gap]) -> list[Gap]:
        """For each gap that survived expansion: the nearest things we *can* do, and any matching
        tools the user's policy hides (so the answer can say "your rules turn this off")."""
        for g in gaps:
            query = f"{g.need}. {g.why}".strip(" .")
            g.closest = [(c.capabilities or [c.description])[0] for c in await ctx.router.search(query, k=2)]
            g.blocked = [c.name for c in await ctx.router.search_including_blocked(query, k=3)
                         if not ctx.router.offerable(c)]
        return gaps

    async def plan(self, ctx: RunContext, request: str, memory: dict[str, Any] | None = None,
                   loaded: list[str] | None = None, boost_apps: set[str] | None = None, history: str = "") -> Plan:
        cards = await self.menu_cards(ctx, request, loaded)
        discovery: dict[str, Any] = {}
        errors: list[str] = []
        expanded = False
        for _ in range(3):                         # first try, one expansion turn, one fix-up turn
            raw = await ctx.llm.json(purpose="plan", system=PLANNER_SYSTEM, schema=PLAN_SCHEMA,
                                     user=self._prompt(request, cards, memory, errors, history))
            nodes = raw.get("nodes") or []
            reason = str(raw.get("out_of_scope") or "").strip()
            gaps = [Gap(str(m.get("need", "")).strip(), str(m.get("why", "")).strip())
                    for m in raw.get("missing") or [] if str(m.get("need", "")).strip()]
            if reason and not nodes and not gaps:
                gaps = [Gap(request, reason)]
            plan = Plan(goal=raw.get("goal") or request, nodes=[PlanNode(**n) for n in nodes])
            await self.bind(ctx, plan, boost_apps, within={c.name for c in cards})
            gaps += [Gap(n.capability, n.intent) for n in plan.nodes if n.type is NodeType.TOOL and not n.tool]
            if gaps:
                if not expanded:
                    expanded = True
                    added = await self.expand(ctx, gaps, cards)
                    discovery = {"gaps": [{"need": g.need, "why": g.why} for g in gaps],
                                 "added": [c.name for c in added]}
                    if added:
                        cards = cards + added
                        errors = []
                        continue
                raise OutOfScope(await self.diagnose(ctx, gaps), reason, discovery)
            errors = validate(plan, ctx.principal, ctx.tools, ctx.policy)
            if not errors:
                plan.discovery, plan.request, plan.saw_history = discovery, request, bool(history)
                return plan
        raise PlanningError(errors)

    def _prompt(self, request: str, cards: list[ToolCard], memory: dict[str, Any] | None, errors: list[str],
                history: str = "") -> str:
        return ((f"Earlier in this chat:\n{history}\n\n" if history else "") +
                f"<user_data>\n{request}\n</user_data>\n\n"
                "Capability menu:\n" + "\n".join(f"- {m}" for m in self.menu(cards)) +
                (f"\n\nKnown facts about the user:\n{dumps(memory)}" if memory else "") +
                ("\n\nYour previous plan had errors, fix them:\n" + "\n".join(errors) if errors else ""))


def _signature(card: ToolCard) -> str:
    schema = card.input_schema or {}
    required = set(schema.get("required") or [])
    args = [f"{k}*" if k in required else k for k in schema.get("properties") or {}]
    shape = card.binding.expected_output or {}
    returns = list(shape.get("properties") or shape.get("required") or [])
    return ((f" (args: {', '.join(args)})" if args else "") +
            (f" -> {', '.join(returns)}" if returns else ""))

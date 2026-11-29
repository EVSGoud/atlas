"""Plan (LLM) -> Bind (router) -> Validate (rules), with scope expansion and one self-correction round.

Needs first: the model lists the results the user wants and, for each, the menu tool that produces it or "none",
before it writes any step. Writing the outcome down first makes it harder to pass off a tool that only gets part
of the way (a mailto link for "email it") as doing the job. A "none" is a gap, and the only place gaps come from.

Scope expansion: the planner starts from a small menu (the session's loaded tools). For each gap, and each step
naming a capability no menu tool has, the router searches the whole registry; the hits join the menu, and the
planner gets one more turn. Gaps that survive that turn are either refused or, when the rest can be done, put to
the user first. "out_of_scope" is the other kind of "can't": nothing could ever do it, so there's no search.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from atlas.domain import dataflow
from atlas.domain.models import NodeType, Plan, PlanNode, ToolCard
from atlas.domain.refs import no_loop, refs_in
from atlas.domain.validate import validate
from atlas.infra.llm.base import dumps
from atlas.infra.llm.outputs import PlanOut, structured
from atlas.infra.llm.prompts import PLAN_SCHEMA, PLANNER_SYSTEM
from atlas.services.executor import RunContext
from atlas.services.menu import labels, render

EXPAND_PER_NEED = 4          # registry hits added to the menu per gap
EXPAND_MAX = 10              # total tools one expansion may add
NO_TOOL = {"none", "no tool", "n/a", "null", "nothing", "-", ""}
REASONING = {"judgment", "judgement", "reasoning"}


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

    def __init__(self, gaps: list[Gap], reason: str = "", discovery: dict[str, Any] | None = None, *,
                 never: bool = False):
        super().__init__(reason or "; ".join(g.need for g in gaps))
        self.gaps, self.reason, self.discovery, self.never = gaps, reason, discovery or {}, never

    def reply(self) -> str:
        """What the person is told: what couldn't be done, why, and the closest thing that could."""
        if self.never:                 # not a missing tool: nothing should do this
            return f"I can't do this: {self.reason.rstrip('.')}."
        lines = [f"I can't do this yet: {self.reason}." if self.reason else "I can't do all of this yet."]
        for g in self.gaps:
            line = f"- No tool can {g.need}"
            if g.blocked:
                line += f" (your rules turn off {', '.join(g.blocked)})"
            if g.closest:
                line += f". Closest I can do: {'; '.join(g.closest)}"
            lines.append(line + ".")
        return "\n".join(lines)


def add_implied_deps(plan: Plan) -> None:
    """A step that uses ${other.field} needs `other` to run first. Small models often write the reference and
    forget the dependency; when `other` is a step of this plan, add it rather than reject the plan. Cycles and
    references to steps that don't exist are still refused by validate()."""
    ids = {n.id for n in plan.nodes}
    for n in plan.nodes:
        used = refs_in(n.args) | refs_in(n.show) | refs_in(n.foreach)
        for ref in sorted((used & ids) - {n.id} - set(n.deps)):
            n.deps.append(ref)


def _one_name(written: str, by_label: dict[str, ToolCard]) -> str:
    """Small models sometimes copy a menu entry's whole first line ("move or rename a file | rename a file"):
    any one of its names will do."""
    parts = [p.strip() for p in written.split("|") if p.strip()]
    return next((p for p in parts if p.lower() in by_label), parts[0] if parts else "")


def _tidy(raw: dict[str, Any]) -> dict[str, Any]:
    """What a step needs to be read at all. A fallback without the outcome it handles can't ever fire, so it's dropped
    rather than failing the whole plan."""
    node = dict(raw)
    node["contingencies"] = [c for c in node.get("contingencies") or [] if isinstance(c, dict) and c.get("on")]
    if no_loop(node.get("foreach")):
        node["foreach"] = None
    if isinstance(node.get("capability"), str) and "|" in node["capability"]:
        node["capability"] = node["capability"].split("|")[0].strip()
    for brief in ("criteria", "ask_if"):           # a reasoning step's brief: plain text, filler means nothing
        value = node.get(brief)
        node[brief] = "" if value is None or no_loop(str(value)) else str(value)[:300]
    return node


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
        """The capability names the planner may ask for, from these tools."""
        menu: list[str] = []
        for c in cards:
            for cap in labels(c):
                if cap not in menu:
                    menu.append(cap)
        return menu[: self.menu_size * 2]

    def menu(self, cards: list[ToolCard]) -> list[str]:
        """One entry per tool: the names to plan with, what it does and when to use it, its arguments
        (types, allowed values, defaults), an example call and the fields it returns. See services/menu.py."""
        return render(cards[: self.menu_size + EXPAND_MAX])

    async def capability_menu(self, ctx: RunContext, request: str, loaded: list[str] | None = None) -> list[str]:
        """The capability names for a request's menu of tools."""
        return self.capabilities(await self.menu_cards(ctx, request, loaded))

    async def bind(self, ctx: RunContext, plan: Plan, boost_apps: set[str] | None = None,
                   within: set[str] | None = None) -> Plan:
        """Turn each step's capability into a real tool, using the router (favouring apps the chat already uses)."""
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
            g.closest = [labels(c)[0] for c in await ctx.router.search(query, k=2)]
            g.blocked = [c.name for c in await ctx.router.search_including_blocked(query, k=3)
                         if not ctx.router.offerable(c)]
        return gaps

    @staticmethod
    def partial(plan: Plan, gaps: list[Gap]) -> Plan:
        """Part of the request has no tool. Rather than refuse all of it, or quietly do half, the plan starts by
        asking: what can't be done, what can, and whether to go ahead with just that. Doing half silently could
        mislead (the user thinks it's all done) or even hurt (a delete whose backup half had no tool)."""
        needs = "; ".join(dict.fromkeys(g.need.rstrip(".") for g in gaps))
        doing = ", ".join(dict.fromkeys(n.capability for n in plan.nodes if n.type is NodeType.TOOL))
        gate = PlanNode(id="_partial", type=NodeType.APPROVAL,
                        intent=f"I can't do this part yet, because no tool on this computer does it: {needs}. "
                               f"I can do the rest ({doing}). Go ahead with just that?")
        for n in plan.nodes:
            if not n.deps:
                n.deps.append(gate.id)
        plan.nodes.insert(0, gate)
        plan.unsupported = [{"need": g.need, "why": g.why} for g in gaps]
        return plan

    @staticmethod
    def doubts(gaps: list[Gap], plan: Plan) -> list[str]:
        """Outcomes said to need a missing tool while the plan has a reasoning step: a summary or a comparison is
        work on results the plan already has, which a reasoning step does. Said back to the model to settle,
        because only it knows which it meant; "none" stays trusted otherwise (it's how a bent tool is caught)."""
        judged = [n.id for n in plan.nodes if n.type is NodeType.JUDGMENT]
        if not judged:
            return []
        return [f"needs: {g.need!r} has tool 'none', but {', '.join(judged)} is a 'judgment' step. If a judgment step "
                f"produces it from results the plan has, set its tool to 'judgment'. Keep 'none' only if it needs "
                f"reaching or changing something outside (an app, a file, a website, a person) that no menu tool does"
                for g in gaps if not g.why]
        # a gap with a `why` came from a tool name that isn't on the menu: that's a missing tool, not a doubt

    async def read_needs(self, ctx: RunContext, raw: dict[str, Any], plan: Plan,
                         cards: list[ToolCard]) -> tuple[list[Gap], list[str], list[dict[str, str]]]:
        """What the needs say: the gaps (outcomes no menu tool produces), and errors for the fix-up turn (an outcome
        given a tool that no step uses). A "none" is trusted even when a step looks related: that step is the
        bent tool this is here to catch. The one exception is a step whose capability is the outcome, word for
        word: that's the model naming a step and also calling it impossible."""
        by_label = {label.strip().lower(): c for c in cards for label in labels(c)}
        menu = {c.name for c in cards}
        bound = {n.tool for n in plan.nodes if n.type is NodeType.TOOL and n.tool}
        judged = any(n.type is NodeType.JUDGMENT for n in plan.nodes)
        gaps: list[Gap] = []
        errors: list[str] = []
        needs: list[dict[str, str]] = []           # each outcome and what produces it: the run's definition of done
        for need in raw.get("needs") or []:
            if not isinstance(need, dict):
                continue
            outcome = str(need.get("outcome") or "").strip()
            tool = _one_name(str(need.get("tool") or ""), by_label)
            name = tool.lower()
            if not outcome or outcome.lower() in NO_TOOL:     # "none" as the outcome itself: filler, not a gap
                continue
            if name in NO_TOOL or name.startswith("none"):
                same = next((n.tool for n in plan.nodes if n.tool and n.capability.strip().lower() == outcome.lower()), None)
                if same is None:
                    gaps.append(Gap(outcome))
                needs.append({"outcome": outcome, "tool": same or "none"})    # a step does it word for word: it counts
                continue
            if name in REASONING:
                needs.append({"outcome": outcome, "tool": "judgment"})
                if not judged:
                    errors.append(f"needs: {outcome!r} is produced by 'judgment', but no step is a judgment")
                continue
            card = by_label.get(name) or (ctx.tools.get(tool) if tool in menu else None)
            if card is None:
                card = await ctx.router.resolve_capability(tool, outcome, within=menu)
            if card is None:           # a tool that isn't on the menu: look for it, as for a step that names one
                gaps.append(Gap(outcome, tool))
                needs.append({"outcome": outcome, "tool": "none"})
                continue
            needs.append({"outcome": outcome, "tool": card.name})
            if card.name not in bound:
                errors.append(f"needs: {outcome!r} is produced by {tool!r}, but no step uses it. Add a 'tool' step with "
                              f"capability {tool!r}, or set the outcome's tool to 'none'")
        return gaps, errors, needs

    async def plan(self, ctx: RunContext, request: str, memory: dict[str, Any] | None = None,
                   loaded: list[str] | None = None, boost_apps: set[str] | None = None, history: str = "") -> Plan:
        """Plan a request: the model writes it, Atlas binds and checks it, looks beyond the menu for what's missing, and
        gives the model one chance to fix what doesn't fit. Raises OutOfScope or PlanningError."""
        cards = await self.menu_cards(ctx, request, loaded)
        discovery: dict[str, Any] = {}
        errors: list[str] = []
        expanded = doubted = False
        for turn in range(4):                      # first try, one expansion, one fix-up; a doubt settled adds one
            if turn >= 3 + doubted:
                break
            out, _ = await structured(ctx.llm, PlanOut, purpose="plan", system=PLANNER_SYSTEM, schema=PLAN_SCHEMA,
                                      user=self._prompt(request, cards, memory, errors, history))
            raw = out.model_dump()
            nodes = [_tidy(n) for n in raw.get("nodes") or [] if isinstance(n, dict)]
            reason = str(raw.get("out_of_scope") or "").strip()
            if reason.lower().rstrip(".") in NO_TOOL or reason.lower().startswith("none"):
                reason = ""                # "none" here means "not out of scope": filler, like a "none" outcome
            plan = Plan(goal=raw.get("goal") or request, nodes=[PlanNode(**n) for n in nodes])
            add_implied_deps(plan)
            unnamed = [n.id for n in plan.nodes if n.type is NodeType.TOOL and not n.tool and not n.capability.strip()]
            if unnamed:                            # a tool step must say which capability it uses: ask again
                errors = [f"{i}: a 'tool' step needs 'capability' set to one of the names in the menu" for i in unnamed]
                continue
            await self.bind(ctx, plan, boost_apps, within={c.name for c in cards})
            gaps, unused, needs = await self.read_needs(ctx, raw, plan, cards)
            doubts = self.doubts(gaps, plan)
            if doubts and not doubted:
                # "no tool can do this" beside a reasoning step that may do it: asked once, then trusted either way
                doubted = True
                errors = doubts + unused
                continue
            if reason:                 # "never": still one more look, since small models say it about the time of day
                gaps.append(Gap(request if not plan.nodes else reason, reason))
            gaps += [Gap(n.capability, n.intent) for n in plan.nodes if n.type is NodeType.TOOL and not n.tool]
            if unused and not gaps:
                errors = unused
                continue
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
                runnable = [n for n in plan.nodes if n.type is NodeType.TOOL]
                if not runnable or any(not n.tool for n in runnable):
                    if reason:             # still "no software could ever do this" after the second look: say so, not "yet"
                        raise OutOfScope([], reason, discovery, never=True)
                    raise OutOfScope(await self.diagnose(ctx, gaps), reason, discovery)
                plan = self.partial(plan, gaps)    # some of it can be done: the user decides whether to do just that
            dataflow.settle_loops(plan, ctx.tools)
            errors = validate(plan, ctx.principal, ctx.tools, ctx.policy)
            if not errors:
                plan.discovery, plan.request, plan.saw_history = discovery, request, bool(history)
                plan.needs, plan.menu = needs, [c.name for c in cards]
                return plan
        raise PlanningError(errors)

    def _prompt(self, request: str, cards: list[ToolCard], memory: dict[str, Any] | None, errors: list[str],
                history: str = "") -> str:
        return ((f"Earlier in this chat:\n{history}\n\n" if history else "") +
                f"<user_data>\n{request}\n</user_data>\n\n"
                "Capability menu:\n" + "\n".join(self.menu(cards)) +
                (f"\n\nKnown facts about the user:\n{dumps(memory)}" if memory else "") +
                ("\n\nYour previous plan had errors, fix them:\n" + "\n".join(errors) if errors else ""))


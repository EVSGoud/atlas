"""Static checks on a bound plan, before anything runs."""
from __future__ import annotations

import fnmatch

from atlas.models import NodeType, Plan, Principal, Risk, SagaType
from atlas.planner.refs import refs_in
from atlas.policy.engine import Effect, PolicyEngine
from atlas.registry.catalog import Catalog

MAX_NODES = 16


def topo_order(plan: Plan) -> list[str]:
    """Kahn's algorithm. Raises ValueError on a cycle."""
    indeg = {n.id: 0 for n in plan.nodes}
    for n in plan.nodes:
        for d in n.deps:
            indeg[n.id] += 1
    ready = [i for i, d in indeg.items() if d == 0]
    order: list[str] = []
    while ready:
        cur = ready.pop(0)
        order.append(cur)
        for n in plan.nodes:
            if cur in n.deps:
                indeg[n.id] -= 1
                if indeg[n.id] == 0:
                    ready.append(n.id)
    if len(order) != len(plan.nodes):
        raise ValueError("plan has a cycle")
    return order


def ancestors(plan: Plan, node_id: str) -> set[str]:
    out: set[str] = set()
    stack = list(plan.node(node_id).deps)
    while stack:
        cur = stack.pop()
        if cur not in out:
            out.add(cur)
            stack.extend(plan.node(cur).deps)
    return out


def may_need_approval(policy: PolicyEngine, tool: str, risk: Risk) -> bool:
    if risk in (Risk.SEND, Risk.DESTRUCTIVE):
        return True
    return any(r.effect is Effect.ASK and fnmatch.fnmatch(tool, r.tool) for r in policy.rules)


def validate(plan: Plan, principal: Principal, catalog: Catalog, policy: PolicyEngine) -> list[str]:
    errors: list[str] = []
    ids = [n.id for n in plan.nodes]
    if len(ids) != len(set(ids)):
        errors.append("duplicate node ids")
    if len(ids) > MAX_NODES:
        errors.append(f"plan has {len(ids)} nodes; limit is {MAX_NODES}")
    for n in plan.nodes:
        for d in n.deps:
            if d not in ids:
                errors.append(f"{n.id}: unknown dependency {d}")
    if errors:
        return errors
    try:
        topo_order(plan)
    except ValueError as e:
        return [str(e)]

    for n in plan.nodes:
        anc = ancestors(plan, n.id)
        allowed_roots = anc | ({"item"} if (n.foreach or n.item_ctx is not None) else set())
        for field, value in (("args", n.args), ("foreach", n.foreach), ("show", n.show)):
            for root in refs_in(value):
                if root not in allowed_roots:
                    errors.append(f"{n.id}.{field}: ${{{root}}} is not an upstream node")
        if n.type is NodeType.TOOL:
            card = catalog.get(principal.user_id, n.tool or "")
            if card is None:
                errors.append(f"{n.id}: no tool bound for capability {n.capability!r}")
                continue
            if not policy.can_offer(principal, card):
                errors.append(f"{n.id}: tool {card.name} is not permitted")
            saga = card.binding.saga.type
            if saga is SagaType.PIVOT or card.risk in (Risk.SEND, Risk.DESTRUCTIVE):
                for later in plan.descendants(n.id):
                    lc = catalog.get(principal.user_id, plan.node(later).tool or "")
                    if lc and lc.binding.saga.type is SagaType.COMPENSATABLE:
                        errors.append(f"saga order: compensatable {later} runs after irreversible {n.id}")
            if may_need_approval(policy, card.name, card.risk):
                if not any(plan.node(a).type is NodeType.APPROVAL for a in anc):
                    errors.append(f"{n.id}: {card.name} needs an approval step before it")
    return errors

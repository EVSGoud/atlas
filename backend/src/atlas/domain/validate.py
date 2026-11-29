"""Static checks on a bound plan, before anything runs. Approvals aren't one of them: they happen when a
call is about to run (Executor._invoke), so the plan never has to remember them."""
from __future__ import annotations

from atlas.domain import dataflow
from atlas.domain.args import check_args
from atlas.domain.models import NodeType, Plan, Principal, Risk, SagaType, ToolSet
from atlas.domain.policy import PolicyEngine
from atlas.domain.refs import refs_in

MAX_NODES = 16


def topo_order(plan: Plan) -> list[str]:
    """Kahn's algorithm. Raises ValueError on a cycle."""
    indeg = {n.id: 0 for n in plan.nodes}
    for n in plan.nodes:
        indeg[n.id] += len(n.deps)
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
    """Every step this one depends on, directly or not."""
    out: set[str] = set()
    stack = list(plan.node(node_id).deps)
    while stack:
        cur = stack.pop()
        if cur not in out:
            out.add(cur)
            stack.extend(plan.node(cur).deps)
    return out


def validate(plan: Plan, principal: Principal, tools: ToolSet, policy: PolicyEngine) -> list[str]:
    """What's wrong with a bound plan before it runs: repeated step ids, too many steps, dependencies that don't exist,
    references to steps that don't come before, steps with no tool, and the data-flow checks. [] when it can run."""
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

    errors += dataflow.check(plan, tools)          # foreach is a list; every ${step.field} exists and fits
    for n in plan.nodes:
        anc = ancestors(plan, n.id)
        allowed_roots = anc | ({"item"} if (n.foreach or n.item_ctx is not None) else set())
        for field, value in (("args", n.args), ("foreach", n.foreach), ("show", n.show)):
            for root in refs_in(value):
                if root not in allowed_roots:
                    errors.append(f"{n.id}.{field}: ${{{root}}} is not an upstream node")
        if n.type is NodeType.TOOL:
            card = tools.get(n.tool or "")
            if card is None:
                errors.append(f"{n.id}: no tool bound for capability {n.capability!r}")
                continue
            if not policy.can_offer(principal, card):
                errors.append(f"{n.id}: tool {card.name} is not permitted")
            errors += [f"{n.id}: {p}" for p in check_args(card, n.args)]
            saga = card.binding.saga.type
            if saga is SagaType.PIVOT or card.risk in (Risk.SEND, Risk.DESTRUCTIVE):
                for later in plan.descendants(n.id):
                    lc = tools.get(plan.node(later).tool or "")
                    if lc and lc.binding.saga.type is SagaType.COMPENSATABLE:
                        errors.append(f"saga order: compensatable {later} runs after irreversible {n.id}")
    return errors

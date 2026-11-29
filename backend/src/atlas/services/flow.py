"""A run as a graph the app can draw: its steps, what passed between them, and what each step was given and gave back.

Built from what a run already keeps: the plan (steps and their references), each step's state, the trace (when things
happened and what was decided), and the audit trail (each tool call's exact arguments and result, already redacted).
Values are shaped and cut short for display; nothing here is new data about the run.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.domain.guardrails.output_guard import shape
from atlas.domain.guardrails.patterns import redact
from atlas.domain.models import Plan
from atlas.domain.refs import REF
from atlas.infra.db.repositories import AuditTrail, RunRepo

MAX_VALUE_CHARS = 3_000
DECISIONS = {"repair_decision", "picked", "replanned", "replan_rejected", "patched", "contingency", "retry", "paused",
             "approval_decision", "user_answer", "node_skipped", "unexpected", "call_failed", "quarantined", "judgment",
             "recovered", "repair_unworkable", "node_edited", "node_removed", "looked_up", "stopped"}


def _show(value: Any) -> str:
    """A value as the app shows it: shaped like a model would see it, secrets out, short."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    text = redact(json.dumps(shape(value), indent=1, default=str, ensure_ascii=False))
    return text if len(text) <= MAX_VALUE_CHARS else text[:MAX_VALUE_CHARS] + "\n… (shortened)"


def _depths(plan: Plan) -> dict[str, int]:
    """Each step's column: one more than the furthest step it waits for."""
    depth: dict[str, int] = {}

    def of(nid: str, seen: frozenset[str] = frozenset()) -> int:
        if nid in depth:
            return depth[nid]
        node = plan.node(nid)
        deps = [d for d in node.deps if d not in seen and any(n.id == d for n in plan.nodes)]
        depth[nid] = 1 + max((of(d, seen | {nid}) for d in deps), default=-1)
        return depth[nid]

    for n in plan.nodes:
        of(n.id)
    return depth


def _edges(plan: Plan) -> list[dict[str, str]]:
    """One edge per dependency, labelled with the fields that pass along it."""
    ids = {n.id for n in plan.nodes}
    out: dict[tuple[str, str], list[str]] = {}
    for n in plan.nodes:
        texts = [json.dumps(n.args, default=str)] + ([n.foreach] if n.foreach else [])
        for text in texts:
            for m in REF.finditer(text):
                root, path = m.group(1), m.group(2).lstrip(".")
                source = root if root in ids else None
                if root == "item" and n.foreach:            # an item of the list this step repeats over
                    first = REF.search(n.foreach)
                    source = first.group(1) if first else None
                    path = "each item" + (f" › {path.removeprefix('root').lstrip('.')}" if path.startswith("root.") else "")
                if source and source != n.id:
                    labels = out.setdefault((source, n.id), [])
                    if path and path not in labels:
                        labels.append(path)
        for d in n.deps:
            if d in ids:
                out.setdefault((d, n.id), [])
    return [{"from": a, "to": b, "label": ", ".join(labels[:2]) + (" …" if len(labels) > 2 else "")}
            for (a, b), labels in out.items()]


async def flow(s: AsyncSession, user_id: str, run_id: str) -> dict[str, Any]:
    """A run as a graph: its steps in the order they can run, what passed between them, and each step's arguments,
    result and decisions."""
    from atlas.services.assistant import _loaded  # the run's stored results, by reference

    row = await RunRepo(s, user_id).get(run_id)              # only the owner's runs
    snap = await _loaded(s, run_id, row.snapshot or {})
    if not snap.get("plan"):
        return {"run_id": run_id, "status": row.status, "nodes": [], "edges": []}
    plan = Plan.model_validate(snap["plan"])
    state, partial, trace = snap.get("state") or {}, snap.get("partial") or {}, snap.get("trace") or []
    calls: dict[str, list[dict[str, Any]]] = {}
    for e in reversed(await AuditTrail(s, user_id).list(run_id=run_id, limit=1000)):
        if e.event == "tool_call":
            node = e.detail.get("node") or next((n.id for n in plan.nodes if n.tool == e.tool), "")
            calls.setdefault(node, []).append({"tool": e.tool, "branch": e.detail.get("branch"), "ok": e.detail.get("ok"),
                                               "status": e.detail.get("status"), "args": _show(e.detail.get("args")),
                                               "result": _show(e.detail.get("result"))})
    timing: dict[str, dict[str, float]] = {}
    events: dict[str, list[dict[str, Any]]] = {}
    for e in trace:
        nid = e.get("node") or e.get("at")
        if not nid:
            continue
        if e["event"] == "node_start":
            timing.setdefault(nid, {}).setdefault("start", e.get("t", 0))
        elif e["event"] in ("node_done", "node_skipped"):
            timing.setdefault(nid, {})["end"] = e.get("t", 0)
        if e["event"] in DECISIONS:
            detail = {k: v for k, v in e.items() if k not in ("t", "event", "node", "at")}
            if e["event"] == "judgment":
                detail = {"output": _show(e.get("output"))}
            events.setdefault(nid, []).append({"event": e["event"], "t": e.get("t"), **detail})
    depth = _depths(plan)
    rows: dict[int, int] = {}
    nodes = []
    for n in plan.nodes:
        col = depth.get(n.id, 0)
        slot = rows.get(col, 0)
        rows[col] = slot + 1
        items = [{"branch": r.get("branch"), "status": r.get("status"), "note": r.get("note") or ""}
                 for r in (partial.get(n.id) or {}).values()] if n.foreach else []
        t = timing.get(n.id, {})
        nodes.append({"id": n.id, "type": n.type.value, "label": n.capability or n.intent or n.id, "intent": n.intent,
                      "tool": n.tool, "app": (n.tool or "").split("__")[0], "state": state.get(n.id, "removed"),
                      "origin": n.origin, "foreach": n.foreach, "items": items, "returns": n.returns,
                      "column": col, "row": slot,
                      "seconds": round(t["end"] - t["start"], 2) if "end" in t and "start" in t else None,
                      "calls": calls.get(n.id, []), "events": events.get(n.id, []),
                      "output": _show(snap.get("outputs", {}).get(n.id)) if n.type.value == "judgment" else None})
    return {"run_id": run_id, "status": row.status, "nodes": nodes, "edges": _edges(plan)}

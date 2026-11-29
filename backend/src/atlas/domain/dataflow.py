"""Type-checking a plan's data flow before it runs.

A step uses an earlier result as ${step.path}. Before anything runs, each such reference is followed through the
declared output of the step it points at: the field has to exist, and what's there has to fit where it's used (a list
can't go where text is expected; `foreach` needs a list). Literal arguments get the same type check the call itself
would make. Problems go back to the planner in its fix-up turn, worded for it.

Only what's known is checked. A tool with no declared output, or one imported from MCP or OpenAPI (whose schemas are
often incomplete), is taken on trust here and checked when its result arrives instead.
"""
from __future__ import annotations

import re
from typing import Any

from atlas.domain.models import NodeType, Plan, PlanNode, ToolSet
from atlas.domain.refs import REF
from atlas.domain.tool_args import check_args as check_values

TRUSTED_SOURCES = {"native", "contract"}       # schemas Atlas or the registrant wrote: a missing field is a real mistake
_PARTS = re.compile(r"\.([a-zA-Z0-9_\-]+)|\[(\d+)\]")
# what a value of one type may be used as, given the coercions the call makes (domain/tool_args._coerce)
_FITS = {"string": {"string", "number", "integer"}, "number": {"number", "integer", "string"},
         "integer": {"integer", "string"}, "boolean": {"boolean", "string"},
         "array": {"array", "string", "number", "integer"}, "object": {"object"}}


def returns_schema(node: PlanNode) -> dict[str, Any] | None:
    """A judgment step's declared result: `returns: ["path:string", "reason"]`."""
    if not node.returns:
        return None
    props: dict[str, Any] = {}
    for entry in node.returns:
        name, _, kind = str(entry).partition(":")
        props[name.strip()] = {"type": kind.strip()} if kind.strip() in _FITS else {}
    return {"type": "object", "properties": props, "required": list(props)}


def check(plan: Plan, tools: ToolSet) -> list[str]:
    """What's wrong with a plan's data flow before it runs: references to fields a step doesn't return, loops over
    something that isn't a list. [] when it's fine."""
    errors: list[str] = []
    for n in plan.nodes:
        if n.foreach is not None:
            errors += _check_foreach(plan, tools, n)
        card = tools.get(n.tool or "") if n.type is NodeType.TOOL else None
        props = ((card.input_schema or {}).get("properties") or {}) if card else {}
        for name, value in n.args.items():
            want = props.get(name) if isinstance(props.get(name), dict) else None
            for text in _strings(value):
                for m in REF.finditer(text):
                    whole = REF.fullmatch(text.strip()) is not None and text is value
                    errors += _check_ref(plan, tools, n, f"{n.id}.args.{name}", m, want if whole else None)
        if card is not None:
            literal = {k: v for k, v in n.args.items() if not any(REF.search(t) for t in _strings(v))}
            for name, value in literal.items():
                spec = props.get(name)
                if isinstance(spec, dict) and spec.get("type"):
                    _, problems = check_values({"type": "object", "properties": {name: spec}}, {name: value})
                    errors += [f"{n.id}.args.{name}: {p}" for p in problems]
    return errors


_BARE = re.compile(r"^(?:([a-zA-Z0-9_\-]+)\.)?([a-zA-Z0-9_\-]+)$")


def settle_loops(plan: Plan, tools: ToolSet) -> None:
    """'foreach' written as a bare name ("matches", or "find.matches") means a list from an earlier step. When exactly
    one step this one could follow returns a list by that name, it's written out as the reference it meant
    (${find.matches}) and the step waits for it. Anything less certain is left as it is, for check() to explain."""
    for n in plan.nodes:
        text = str(n.foreach or "").strip()
        m = _BARE.fullmatch(text)
        if not text or REF.fullmatch(text) or m is None:
            continue
        step, field = m.group(1), m.group(2)
        later = plan.descendants(n.id) | {n.id}
        found = []
        for p in plan.nodes:
            if p.id in later or (step and p.id != step):
                continue
            schema, _, _ = _source(plan, tools, n, p.id)
            if not step and p.id == field and _type(schema) == "array":
                found.append(f"${{{p.id}}}")            # the step itself returns the list
                continue
            props = (schema or {}).get("properties")
            if isinstance(props, dict) and isinstance(props.get(field), dict) and _type(props[field]) == "array":
                found.append(f"${{{p.id}.{field}}}")
        if len(found) == 1:
            n.foreach = found[0]
            root = REF.fullmatch(found[0]).group(1)     # type: ignore[union-attr]
            if root not in n.deps:
                n.deps.append(root)


def _check_foreach(plan: Plan, tools: ToolSet, n: PlanNode) -> list[str]:
    text = str(n.foreach).strip()
    m = REF.fullmatch(text)
    if m is None:
        return [f"{n.id}.foreach: 'foreach' repeats a step once for each item of a list from an earlier step, written "
                f"as a reference like ${{find.matches}}. {text!r} isn't one. Leave 'foreach' out to run the step once."]
    return _check_ref(plan, tools, n, f"{n.id}.foreach", m, {"type": "array"}, strict_type=True)


def _check_ref(plan: Plan, tools: ToolSet, n: PlanNode, where: str, m: re.Match[str], want: dict[str, Any] | None,
               strict_type: bool = False) -> list[str]:
    root, path = m.group(1), m.group(2)
    found, name, trusted = _source(plan, tools, n, root)
    if found is None:
        return []                                   # unknown output: checked when the result arrives
    schema: Any = found
    for field, index in _PARTS.findall(path):
        if index:
            if _type(schema) not in (None, "array"):
                return [f"{where}: {m.group(0)} takes item {index} of {name}'s {_label(schema)}, which isn't a list"]
            schema = schema.get("items") if isinstance(schema.get("items"), dict) else {}
            continue
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else None
        if _type(schema) == "array":
            return [f"{where}: {m.group(0)} reads {field!r} from a list; pick one item first, like [0]"]
        if props is None:
            return []                               # an object without declared fields: anything goes
        if field not in props:
            if not trusted:
                return []
            return [f"{where}: {name} gives back no field {field!r}; it has {', '.join(props) or 'no fields'}"]
        schema = props[field] if isinstance(props[field], dict) else {}
    got = _type(schema)
    need = _type(want) if want else None
    fits = got == need if strict_type else got in _FITS.get(need or "", {need})
    if got and need and not fits:
        hint = " (take one item with [0], or add a judgment step that picks one)" if got == "array" else ""
        return [f"{where}: {m.group(0)} is {_label(schema)}, but {_label({'type': need})} is needed here{hint}"]
    return []


def _source(plan: Plan, tools: ToolSet, n: PlanNode, root: str) -> tuple[dict[str, Any] | None, str, bool]:
    """The declared output a reference starts from, the producer's name, and whether its field list can be trusted."""
    if root == "item":
        return None, "item", False                  # a foreach branch's context: checked at run time
    try:
        producer = plan.node(root)
    except KeyError:
        return None, root, False                    # validate() reports unknown steps
    if producer.foreach:
        return {"type": "array"}, root, False       # one record per item: its fields aren't declared
    if producer.type is NodeType.JUDGMENT:
        return returns_schema(producer), root, True
    card = tools.get(producer.tool or "")
    if card is None or not card.binding.expected_output:
        return None, root, False
    return card.binding.expected_output, card.name, card.source in TRUSTED_SOURCES


def _type(schema: dict[str, Any] | None) -> str | None:
    t = (schema or {}).get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    return t if isinstance(t, str) else None


def _label(schema: dict[str, Any]) -> str:
    t = _type(schema)
    return {"array": "a list", "object": "an object", "string": "text", "integer": "a whole number",
            "number": "a number", "boolean": "true/false"}.get(t or "", "a value")


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []

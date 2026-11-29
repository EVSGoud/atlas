"""Native tools: Python coroutines shipped with the server (or a plugin). Their cards are
synced into the database as system tools at startup; the functions stay in-process."""
from __future__ import annotations

import inspect
import re
import types
import typing
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from atlas.domain.models import Binding, Risk, SagaSpec, ToolCard, ToolResult
from atlas.infra.adapters.base import CallContext, NotConnected

NativeFn = Callable[..., Awaitable[Any]]
JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


@dataclass(frozen=True)
class Param:
    """What the model should know about one argument, beyond its Python type:
    `query: Annotated[str, Param("Part of the file name, or a glob like *.pdf", examples=["*.pdf"])]`.
    A plain string works too: `Annotated[str, "Part of the file name"]`."""
    description: str
    minimum: float | None = None
    maximum: float | None = None
    examples: list[Any] = field(default_factory=list)
    pattern: str | None = None             # a regular expression the value must match, e.g. r"^https?://"
    format: str | None = None              # "email", "url" or "date": checked before the plan runs (domain/tool_args)


def arg(description: str, **kw: Any) -> Param:
    """Describe a native tool's argument (its description, allowed values, default…) next to its type."""
    return Param(description, **kw)


JsonType = str | list[str]          # "string", or ["string", "null"] for a field that may be null


def returns(**fields: tuple[JsonType, str] | tuple[JsonType, str, dict[str, Any]]) -> dict[str, Any]:
    """A tool's output schema, from `name=(json_type, description)` or `(json_type, description, extra)`.
    Every field listed is required: the executor checks they're there, and the planner refers to them."""
    props: dict[str, Any] = {}
    for name, spec in fields.items():
        kind, desc, *extra = spec
        props[name] = {"type": kind, "description": desc, **(extra[0] if extra else {})}
    return {"type": "object", "properties": props, "required": list(props)}


def items(**fields: str) -> dict[str, Any]:
    """`items=` for a list of objects in returns(): field name -> json type."""
    return {"items": {"type": "object", "properties": {k: {"type": v} for k, v in fields.items()}}}


def namespaced(app: str, tool: str) -> str:
    """A tool's full name: app and tool, lower-cased and joined with "__" (gmail__send_email)."""
    def clean(s: str) -> str:
        return re.sub(r"[^a-z0-9_]", "_", s.lower()).strip("_")
    return f"{clean(app)}__{clean(tool)}"


class ToolError(Exception):
    """Raise from a native tool to signal a typed failure (status like HTTP)."""

    def __init__(self, message: str, status: int = 500):
        super().__init__(message)
        self.status = status


class NativeRegistry:
    def __init__(self) -> None:
        self.functions: dict[str, NativeFn] = {}
        self.cards: dict[str, ToolCard] = {}

    def tool(
        self, app: str, name: str, description: str, *,
        risk: Risk = Risk.READ, capabilities: list[str] | None = None,
        example_queries: list[str] | None = None, input_schema: dict[str, Any] | None = None,
        input_examples: list[dict[str, Any]] | None = None,
        saga: SagaSpec | None = None, postconditions: list[str] | None = None,
        expected_output: dict[str, Any] | None = None, auth_ref: str | None = None,
        idempotent: bool = False, tags: list[str] | None = None, egress: bool = False, confirm: str = "",
        ranked: bool = False,
    ) -> Callable[[NativeFn], NativeFn]:
        """Register a Python function as a tool: a decorator that records it and builds its card (risk, capabilities,
        input schema from the signature, undo, checks)."""
        def deco(fn: NativeFn) -> NativeFn:
            full = namespaced(app, name)
            self.functions[full] = fn
            self.cards[full] = ToolCard(
                name=full, app=app, description=description, risk=risk, source="native",
                capabilities=capabilities or [], example_queries=example_queries or [], tags=tags or [],
                input_schema=input_schema or _schema_from_signature(fn), input_examples=input_examples or [],
                binding=Binding(kind="native", function=full, saga=saga or SagaSpec(),
                                postconditions=postconditions or [], expected_output=expected_output,
                                auth_ref=auth_ref, idempotent=idempotent, egress=egress, confirm=confirm,
                                ranked=ranked))
            return fn
        return deco


def _schema_from_signature(fn: NativeFn) -> dict[str, Any]:
    """JSON Schema for a native tool's arguments, from its signature. Arguments starting with `_` are
    internal (filled by Atlas, e.g. by an undo step) and never shown to the model."""
    try:
        hints = typing.get_type_hints(fn, include_extras=True)
    except Exception:  # noqa: BLE001  unresolvable annotation: fall back to the names alone
        hints = {}
    props: dict[str, Any] = {}
    required = []
    params = inspect.signature(fn).parameters.values()
    open_ended = any(p.kind is p.VAR_KEYWORD for p in params)         # **kwargs: it takes other arguments too
    for p in params:
        if p.name.startswith("_") or p.kind in (p.VAR_KEYWORD, p.VAR_POSITIONAL):
            continue
        prop = _prop(hints.get(p.name, p.annotation))
        if p.default is p.empty:
            required.append(p.name)
        elif p.default is not None and isinstance(p.default, (str, int, float, bool)):
            prop["default"] = p.default
        props[p.name] = prop
    schema: dict[str, Any] = {"type": "object", "properties": props, "required": required}
    if not open_ended:
        schema["additionalProperties"] = False
    return schema


def _prop(ann: Any) -> dict[str, Any]:
    """One argument's schema: type, enum (Literal), description and limits (Annotated)."""
    out: dict[str, Any] = {}
    if isinstance(ann, str):                     # an annotation get_type_hints couldn't resolve: go by its name
        base = ann.split("[")[0].split("|")[0].strip()
        kind = {"str": "string", "int": "integer", "float": "number", "bool": "boolean", "list": "array",
                "dict": "object"}.get(base)
        return {"type": kind} if kind else {}
    if get_origin(ann) is Annotated:
        ann, *meta = get_args(ann)
        for m in meta:
            if isinstance(m, str):
                out["description"] = m
            elif isinstance(m, Param):
                out["description"] = m.description
                if m.minimum is not None:
                    out["minimum"] = m.minimum
                if m.maximum is not None:
                    out["maximum"] = m.maximum
                if m.examples:
                    out["examples"] = list(m.examples)
                if m.pattern:
                    out["pattern"] = m.pattern
                if m.format:
                    out["format"] = m.format
    if get_origin(ann) in (Union, types.UnionType):                 # Optional[X] / X | None -> X
        inner = [a for a in get_args(ann) if a is not type(None)]
        ann = inner[0] if len(inner) == 1 else ann
    if get_origin(ann) is Literal:
        values = list(get_args(ann))
        kind = JSON_TYPES.get(type(values[0])) if values else None
        return {**({"type": kind} if kind else {}), "enum": values, **out}
    kind = JSON_TYPES.get(get_origin(ann) or ann)
    # unannotated or Any: say nothing rather than claim "string" (arguments are type-checked)
    return {**({"type": kind} if kind else {}), **out}


class NativeAdapter:
    def __init__(self, registry: NativeRegistry) -> None:
        self.registry = registry

    async def call(self, card: ToolCard, args: dict[str, Any], ctx: CallContext) -> ToolResult:
        """Call a native tool's Python function with the arguments, as the person in `ctx`."""
        fn = self.registry.functions.get(card.binding.function or card.name)
        if fn is None:
            return ToolResult(ok=False, error="native function not loaded", status=500)
        try:
            if "_ctx" in inspect.signature(fn).parameters:
                data = await fn(**args, _ctx=ctx)
            else:
                data = await fn(**args)
            return ToolResult(ok=True, data=data, status=200)   # all tool output is untrusted by default
        except ToolError as e:
            return ToolResult(ok=False, error=str(e), status=e.status)
        except TypeError as e:                                   # bad arguments from the model
            return ToolResult(ok=False, error=f"bad arguments: {e}", status=400)
        except NotConnected:
            raise                                                # the run asks the user to sign in
        except FileNotFoundError as e:                           # a failed call the rethink can read, never a dead run
            return ToolResult(ok=False, error=f"not found: {e.filename or e.strerror or e}", status=404)
        except PermissionError as e:
            return ToolResult(ok=False, error=f"not allowed: {e.filename or e.strerror or e}", status=403)
        except OSError as e:
            return ToolResult(ok=False, error=f"{type(e).__name__}: {e.strerror or e}", status=500)
        except Exception as e:  # noqa: BLE001  a tool's own bug is a failed call, not the end of the run
            return ToolResult(ok=False, error=f"the tool failed: {type(e).__name__}: {e}"[:300], status=500)

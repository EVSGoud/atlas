"""Core data models shared across the system."""
from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class Risk(str, Enum):
    READ = "read"
    WRITE = "write"
    SEND = "send"
    DESTRUCTIVE = "destructive"
    FINANCIAL = "financial"


class SagaType(str, Enum):
    NONE = "none"              # read-only, nothing to undo
    COMPENSATABLE = "compensatable"
    PIVOT = "pivot"            # irreversible
    RETRIABLE = "retriable"    # safe to repeat until success


class SagaSpec(BaseModel):
    type: SagaType = SagaType.NONE
    backup_tool: str | None = None              # runs before the action; result = before-image
    backup_args: dict[str, Any] = Field(default_factory=dict)
    compensate_tool: str | None = None          # undo action
    compensate_args: dict[str, Any] = Field(default_factory=dict)  # templates: ${output.x}, ${backup.y}, ${args.z}


class Binding(BaseModel):
    """How a tool is executed. Never shown to the model."""
    kind: Literal["native", "http", "mcp"]
    # native
    function: str | None = None
    # http
    endpoint: str | None = None
    method: str = "POST"
    arg_placement: Literal["body", "query", "path", "sections"] = "body"
    # sections: each argument goes to path / query / header / body (imported catalogs such as ACI)
    arg_sections: dict[str, str] = Field(default_factory=dict)
    fixed_args: dict[str, dict[str, Any]] = Field(default_factory=dict)   # hidden params with set values
    # how the user's secret is attached: {"type": "api_key"|"oauth2", "location": "header"|"query",
    # "name": "X-Api-Key", "prefix": "Bearer"}; None = bearer token in Authorization (the default)
    auth_scheme: dict[str, Any] | None = None
    # mcp
    server_id: str | None = None
    original_name: str | None = None
    # common
    auth_ref: str | None = None                 # e.g. "google-calendar" connection
    timeout_s: float = 20.0
    max_retries: int = 2
    idempotent: bool = False
    egress: bool = False                        # a native tool that can reach beyond this computer (opens links, runs apps)
    # non-empty: every call is shown to the user and waits for a yes, with this as the reason ("opens a web page
    # in your browser"), whatever its risk and wherever its arguments came from
    confirm: str = ""
    ranked: bool = False                        # results come best first (with a "score" when it can tell)
    destination_args: list[str] = Field(default_factory=list)   # the arguments that say where a call goes
    expected_output: dict[str, Any] | None = None   # JSON-schema-ish: {"type": "object", "required": [...]}
    postconditions: list[str] = Field(default_factory=list)  # e.g. ["nonempty:slots"]
    saga: SagaSpec = Field(default_factory=SagaSpec)


class ToolCard(BaseModel):
    """What discovery and the model see."""
    id: str | None = None                       # database id
    name: str                                   # namespaced: app__tool
    app: str
    description: str
    enriched_description: str = ""
    example_queries: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)  # e.g. ["find free slots"]
    tags: list[str] = Field(default_factory=list)
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    # example argument objects (valid against input_schema): show the model the shape of a good call
    input_examples: list[dict[str, Any]] = Field(default_factory=list)
    risk: Risk = Risk.READ
    owner: str = "system"                        # "system" or a user_id
    enabled: bool = True
    source: Literal["native", "mcp", "openapi", "catalog", "contract"] = "native"
    server_id: str | None = None
    version: int = 1
    binding: Binding

    def schema_hash(self) -> str:
        """A short hash of what the tool says it does and takes: it changes when the tool does."""
        blob = json.dumps({"d": self.description, "s": self.input_schema}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def search_text(self) -> str:
        """All the words the tool can be found by, in one string."""
        return " ".join([
            self.name.replace("__", " ").replace("_", " "), self.app, self.description,
            self.enriched_description, " ".join(self.example_queries),
            " ".join(self.capabilities), " ".join(self.tags),
        ])

    def for_model(self) -> dict[str, Any]:
        """The only representation the LLM ever receives."""
        return {
            "name": self.name,
            "description": self.enriched_description or self.description,
            "input_schema": self.input_schema,
        }


class ToolContract(BaseModel):
    """What a tool says about itself to join the registry. See docs/TOOL_CONTRACT.md."""
    app: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    description: str = Field(min_length=10, max_length=1500)
    endpoint: str = Field(max_length=500)       # {placeholders} are filled from arguments of the same name
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "POST"
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    output_schema: dict[str, Any] | None = None
    risk: Risk | None = None                    # may raise Atlas's own reading; only an admin may lower it
    idempotent: bool = False                    # calling it twice does no harm, so it may retry
    timeout_s: float = Field(default=20.0, gt=0, le=300)
    undo_tool: str | None = None                # another tool of this app, registered first
    undo_args: dict[str, Any] = Field(default_factory=dict)    # templates: ${output.x}, ${args.y}
    auth_ref: str | None = Field(default=None, max_length=100)
    auth_scheme: dict[str, Any] | None = None
    capabilities: list[str] = Field(default_factory=list, max_length=6)
    example_queries: list[str] = Field(default_factory=list, max_length=10)
    destination_args: list[str] = Field(default_factory=list, max_length=10)   # where a call goes: to, channel, url…


class ToolResult(BaseModel):
    ok: bool
    data: Any = None
    error: str | None = None
    status: int | None = None                   # http-ish status when known
    untrusted: bool = True


# ---------- Planning ----------

class NodeType(str, Enum):
    TOOL = "tool"
    JUDGMENT = "judgment"
    APPROVAL = "approval"


class Contingency(BaseModel):
    on: str                                     # outcome label, e.g. "no_result"
    args_patch: dict[str, Any] = Field(default_factory=dict)
    note: str = ""


class PlanNode(BaseModel):
    id: str
    type: NodeType = NodeType.TOOL
    capability: str = ""                        # what the planner wants done
    intent: str = ""
    tool: str | None = None                     # filled by the binder
    args: dict[str, Any] = Field(default_factory=dict)
    deps: list[str] = Field(default_factory=list)
    foreach: str | None = None                  # "${n4.affected}" fan-out
    contingencies: list[Contingency] = Field(default_factory=list)
    show: list[str] = Field(default_factory=list)   # approval: refs to display
    returns: list[str] = Field(default_factory=list)  # judgment: the fields it works out
    criteria: str = ""                          # judgment: how to judge, from the user's own words
    ask_if: str = ""                            # judgment: when only the user can decide
    origin: Literal["plan", "repair", "replan"] = "plan"   # repair and replan steps were written after reading tool output
    # set by the reactive handler on patched nodes: run once for this branch only
    branch: str | None = None
    item_ctx: dict[str, Any] | None = None
    rejoin: str | None = None          # patched node whose result stands in for this branch at `rejoin`


class Plan(BaseModel):
    goal: str
    nodes: list[PlanNode]
    discovery: dict[str, Any] = Field(default_factory=dict)   # scope expansion: gaps found, tools added
    request: str = ""                           # what the user said, word for word
    saw_history: bool = False                   # planned with earlier messages in view: see Executor._outbound
    # parts of the request no tool can do: the plan does the rest, after the user agrees (Planner.partial)
    unsupported: list[dict[str, str]] = Field(default_factory=list)
    needs: list[dict[str, str]] = Field(default_factory=list)   # {outcome, tool}: what "done" means, checked at the end
    menu: list[str] = Field(default_factory=list)               # the tools the planner had; a replan may use only these

    def node(self, node_id: str) -> PlanNode:
        """A step by id; KeyError if there's none."""
        for n in self.nodes:
            if n.id == node_id:
                return n
        raise KeyError(node_id)

    def descendants(self, node_id: str) -> set[str]:
        """Every step that depends on this one, directly or not."""
        out: set[str] = set()
        frontier = [node_id]
        while frontier:
            cur = frontier.pop()
            for n in self.nodes:
                if cur in n.deps and n.id not in out:
                    out.add(n.id)
                    frontier.append(n.id)
        return out


class Principal(BaseModel):
    user_id: str
    scopes: list[str] = Field(default_factory=list)
    channel: str = "api"
    context: Literal["interactive", "scheduled"] = "interactive"
    session_id: str = ""             # the sign-in session (empty for device tokens and jobs)


class ToolSet:
    """The tools one user may see right now (system + their own, minus disabled).
    Built per request from the catalog; everything downstream works on this, never on
    the global catalog, so cross-user access is impossible by construction."""

    def __init__(self, user_id: str, cards: list[ToolCard]) -> None:
        self.user_id = user_id
        self._by_name: dict[str, ToolCard] = {}
        for c in cards:
            if c.owner not in ("system", user_id):
                raise ValueError(f"tool {c.name} belongs to another user")
            # a user's own tool shadows a system tool with the same name
            if c.name not in self._by_name or c.owner == user_id:
                self._by_name[c.name] = c

    def get(self, name: str) -> ToolCard | None:
        """A tool by name, or None."""
        return self._by_name.get(name)

    def all(self) -> list[ToolCard]:
        """Every tool in the set."""
        return list(self._by_name.values())

    def __len__(self) -> int:
        """How many tools are in the set."""
        return len(self._by_name)

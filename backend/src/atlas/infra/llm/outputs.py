"""What each model call may answer, checked.

The JSON schemas in prompts.py hold the model while it writes (a grammar on Ollama, tool calling elsewhere). These
models check what came back: they fix small slips (a string where a list belongs), and refuse anything that would let
a reply do more than its role allows (a retry without arguments, a patch of ten steps, a pick that isn't a number).
A reply that fails gets one more try with the problem in front of the model; after that the caller does something
safe instead, such as skipping the step with a note.
"""
from __future__ import annotations

from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from atlas.infra.llm.base import LLM, LLMError

DEFAULT_PROMPT_CHARS = 60_000      # models that don't say how much they can read: hosted ones read far more
MIN_ROOM = 2_000
MAX_PATCH_STEPS = 8
MAX_EDITS = 12
MAX_OPTIONS, MAX_OPTION_CHARS, MAX_QUESTION_CHARS = 8, 100, 300
T = TypeVar("T", bound="Out")


class Out(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _dicts(v: Any) -> list[dict[str, Any]]:
    if v is None:
        return []
    if not isinstance(v, list):
        raise ValueError("must be a list")
    return [x for x in v if isinstance(x, dict)]


def _texts(v: Any, limit: int = 200) -> list[str]:
    if v is None or v == "":
        return []
    items = v if isinstance(v, list) else [v]
    return [str(x)[:limit] for x in items if str(x).strip()]


class PlanOut(Out):
    needs: list[dict[str, Any]] = Field(default_factory=list)
    goal: str = ""
    nodes: list[dict[str, Any]] = Field(default_factory=list)
    out_of_scope: str = ""

    _lists = field_validator("needs", "nodes", mode="before")(classmethod(lambda cls, v: _dicts(v)))

    @field_validator("goal", "out_of_scope", mode="before")
    @classmethod
    def _text(cls, v: Any) -> str:
        return "" if v is None else str(v)


class JudgmentOut(Out):
    """A reasoning step's answer. Top-level fields other than its decision count as data too (older shape)."""
    model_config = ConfigDict(extra="allow")
    result: dict[str, Any] = Field(default_factory=dict)
    next: Literal["continue", "skip", "replan", "ask", "look_up"] = "continue"
    skip: list[str] = Field(default_factory=list)
    reason: str = ""
    question: str = ""
    options: list[str] = Field(default_factory=list)
    look_up: dict[str, Any] | None = None
    edits: list[dict[str, Any]] | None = None       # with next == "replan": what to change in steps not yet run
    nodes: list[dict[str, Any]] | None = None       # with next == "replan": a whole new set of steps for the rest

    @model_validator(mode="after")
    def _wants(self) -> JudgmentOut:
        if self.next == "look_up":
            want = self.look_up or {}
            if not str(want.get("tool") or "").strip():
                raise ValueError("'look_up' needs the 'tool' to use")
            if not isinstance(want.get("args", {}), dict):
                raise ValueError("'look_up.args' must be an object")
        if self.next == "replan":
            if self.edits is not None and not 1 <= len(self.edits) <= MAX_EDITS:
                raise ValueError(f"'edits' needs 1 to {MAX_EDITS} edits")
            if self.edits and any(e.get("op") not in ("add", "replace", "remove", "set_args") for e in self.edits):
                raise ValueError("each edit's 'op' is add, replace, remove or set_args")
            if self.nodes is not None and not 1 <= len(self.nodes) <= 16:
                raise ValueError("'nodes' needs 1 to 16 steps")
        return self

    @field_validator("edits", "nodes", mode="before")
    @classmethod
    def _steps(cls, v: Any) -> list[dict[str, Any]] | None:
        items = None if v is None else _dicts(v)
        return items or None                           # [] means "none given": the steps are written for it

    @field_validator("result", mode="before")
    @classmethod
    def _result(cls, v: Any) -> Any:
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError("'result' must be an object of named fields")
        return v

    @field_validator("skip", mode="before")
    @classmethod
    def _skip(cls, v: Any) -> list[str]:
        return _texts(v, 100)

    @field_validator("options", mode="before")
    @classmethod
    def _options(cls, v: Any) -> list[str]:
        return _texts(v, MAX_OPTION_CHARS)[:MAX_OPTIONS]

    @field_validator("reason", "question", mode="before")
    @classmethod
    def _short(cls, v: Any) -> str:
        return "" if v is None else str(v)[:MAX_QUESTION_CHARS]

    def data(self) -> dict[str, Any]:
        """The judgment's result fields, together with any extra fields the model added."""
        return {**(self.model_extra or {}), **self.result}


class RepairOut(Out):
    """One rethink decision. Each action has to bring what it needs; how it changes the plan is up to it."""
    action: Literal["retry_with_args", "pick", "swap_tool", "edit_plan", "replan", "patch_subtree", "skip_with_note",
                    "ask_user", "stop", "escalate"]
    reason: str = ""
    args: dict[str, Any] | None = None
    pick: int | None = None
    capability: str | None = None
    nodes: list[dict[str, Any]] | None = None
    edits: list[dict[str, Any]] | None = None
    question: str | None = None
    options: list[str] = Field(default_factory=list)

    @field_validator("edits", mode="before")
    @classmethod
    def _edits(cls, v: Any) -> list[dict[str, Any]] | None:
        return None if v is None else _dicts(v)

    @field_validator("options", mode="before")
    @classmethod
    def _options(cls, v: Any) -> list[str]:
        return _texts(v, MAX_OPTION_CHARS)[:MAX_OPTIONS]

    @field_validator("reason", "question", mode="before")
    @classmethod
    def _short(cls, v: Any) -> str | None:
        return None if v is None else str(v)[:MAX_QUESTION_CHARS]

    @field_validator("nodes", mode="before")
    @classmethod
    def _nodes(cls, v: Any) -> list[dict[str, Any]] | None:
        return None if v is None else _dicts(v)

    @model_validator(mode="after")
    def _brings_what_it_needs(self) -> RepairOut:
        if self.action == "escalate":
            self.action = "replan"
        if self.action == "retry_with_args" and not self.args:
            raise ValueError("retry_with_args needs 'args': an object of the arguments to change")
        if self.action == "pick" and self.pick is None:
            raise ValueError("pick needs 'pick': the index of the candidate")
        if self.action == "swap_tool" and not (self.capability or "").strip():
            raise ValueError("swap_tool needs 'capability'")
        if self.action == "patch_subtree" and not 1 <= len(self.nodes or []) <= MAX_PATCH_STEPS:
            raise ValueError(f"patch_subtree needs 1 to {MAX_PATCH_STEPS} 'nodes'")
        if self.action == "edit_plan":
            if not self.edits or len(self.edits) > MAX_EDITS:
                raise ValueError(f"edit_plan needs 1 to {MAX_EDITS} 'edits'")
            bad = [e for e in self.edits if e.get("op") not in ("add", "replace", "remove", "set_args")]
            if bad:
                raise ValueError("each edit's 'op' is add, replace, remove or set_args")
        if self.action == "replan":
            if self.nodes == []:
                self.nodes = None          # no steps given: they're drafted for it
            if self.nodes is not None and len(self.nodes) > 16:
                raise ValueError("replan takes at most 16 'nodes'")
        if self.action == "ask_user" and not (self.question or self.reason):
            raise ValueError("ask_user needs 'question'")
        return self


class AnswerOut(Out):
    reply: str

    @field_validator("reply", mode="before")
    @classmethod
    def _reply(cls, v: Any) -> str:
        text = "" if v is None else str(v).strip()
        if not text:
            raise ValueError("'reply' is empty")
        return text[:4000]


class SummaryOut(Out):
    summary: str = ""


async def structured(llm: LLM, out: type[T], *, purpose: str, system: str, user: str, schema: dict[str, Any],
                     small: bool = False) -> tuple[T, int]:
    """The reply as `out`, and how many model calls it took (1, or 2 after one corrected try). Raises LLMError when
    the second try is wrong too."""
    raw = await llm.json(purpose=purpose, system=system, user=user, schema=schema, small=small)
    try:
        return out.model_validate(raw), 1
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'answer'}: {x['msg']}" for x in e.errors()[:5])
    raw = await llm.json(purpose=purpose, system=system, schema=schema, small=small,
                         user=f"{user}\n\nYour previous answer couldn't be used ({problems}). Answer again, fixing that.")
    try:
        return out.model_validate(raw), 2
    except ValidationError as e:
        raise LLMError(f"unusable {purpose.split(':')[0]} answer: {e.errors()[0]['msg']}") from e


def room(llm: Any, *fixed: str) -> int:
    """Characters left for data in a prompt, after the parts that are always there. Small local models read little
    (8,192 tokens by default): a prompt longer than that is cut without warning, possibly the rules at its start."""
    total = getattr(llm, "prompt_chars", None)
    total = total if isinstance(total, int) and total > 0 else DEFAULT_PROMPT_CHARS
    return max(MIN_ROOM, total - sum(len(f) for f in fixed))

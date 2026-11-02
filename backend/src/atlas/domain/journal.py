"""Saga journal: every side effect, with what's needed to undo it."""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

from atlas.domain.models import SagaType

_ids = itertools.count(1)


@dataclass
class JournalEntry:
    node: str
    branch: str | None
    tool: str
    args: dict[str, Any]
    output: Any
    saga: SagaType
    backup: Any = None
    compensate_tool: str | None = None
    compensate_args: dict[str, Any] = field(default_factory=dict)
    status: str = "done"            # done | compensated | compensation_failed | irreversible
    note: str = ""
    id: int = field(default_factory=lambda: next(_ids))

    @property
    def undoable(self) -> bool:
        return self.saga is SagaType.COMPENSATABLE and bool(self.compensate_tool) and self.status == "done"


@dataclass
class Journal:
    entries: list[JournalEntry] = field(default_factory=list)

    def add(self, entry: JournalEntry) -> JournalEntry:
        self.entries.append(entry)
        return entry

    def for_branches(self, branches: set[str]) -> list[JournalEntry]:
        return [e for e in self.entries if e.branch in branches]

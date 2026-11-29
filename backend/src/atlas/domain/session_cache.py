"""Session tool cache: decides which tools are loaded for the model right now.

Slots = pinned (always) + warm (used earlier this session, scored) + fresh (router picks).
Total never exceeds `budget`. Hysteresis keeps the set stable between turns, and the
output order is deterministic so unchanged sets produce identical prompt bytes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class _Usage:
    last_turn: int
    calls: int = 0
    successes: int = 0


@dataclass
class SessionToolCache:
    pinned: list[str]
    budget: int = 12
    warm_slots: int = 4
    decay: float = 0.35          # per-turn recency decay
    hysteresis: float = 0.15     # a newcomer must beat an incumbent by this margin
    turn: int = 0
    usage: dict[str, _Usage] = field(default_factory=dict)
    loaded: list[str] = field(default_factory=list)

    def next_turn(self) -> None:
        """Move on to the chat's next message."""
        self.turn += 1

    def record(self, tool: str, success: bool) -> None:
        """Note that a tool was used in this turn, and whether it worked."""
        u = self.usage.setdefault(tool, _Usage(last_turn=self.turn))
        u.last_turn, u.calls = self.turn, u.calls + 1
        u.successes += int(success)

    def score(self, tool: str, relevance: float = 0.0) -> float:
        """How much to keep a tool loaded: how relevant it is now, plus how recently, how often and how well it was used."""
        u = self.usage.get(tool)
        if not u:
            return relevance
        recency = math.exp(-self.decay * (self.turn - u.last_turn))
        freq = math.log1p(u.calls)
        success = u.successes / u.calls if u.calls else 0.0
        return 1.0 * recency + 0.5 * freq + 0.5 * success + relevance

    def assemble(self, fresh: list[str]) -> list[str]:
        """fresh = router results, best first. Returns the tool names to load."""
        chosen: list[str] = list(dict.fromkeys(self.pinned))
        room = self.budget - len(chosen)
        # relevance for fresh tools: rank-based, 1.0 for the best
        relevance = {t: 1.0 - i / max(len(fresh), 1) for i, t in enumerate(fresh)}
        warm = sorted((t for t in self.usage if t not in chosen),
                      key=lambda t: self.score(t, relevance.get(t, 0.0)), reverse=True)[: self.warm_slots]
        candidates: list[tuple[str, float]] = []
        for t in dict.fromkeys(fresh + warm):
            if t in chosen:
                continue
            s = self.score(t, relevance.get(t, 0.0))
            if t in self.loaded:              # incumbent bonus = hysteresis
                s += self.hysteresis
            candidates.append((t, s))
        candidates.sort(key=lambda ts: ts[1], reverse=True)
        chosen += [t for t, _ in candidates[:max(room, 0)]]
        pinned_part = [t for t in chosen if t in self.pinned]
        rest = sorted(t for t in chosen if t not in self.pinned)   # stable order for prompt caching
        self.loaded = pinned_part + rest
        return self.loaded

    # ---- persistence (sessions table) ----
    def to_dict(self) -> dict:  # type: ignore[type-arg]
        """The cache as stored with the chat."""
        return {"turn": self.turn, "loaded": self.loaded,
                "usage": {t: [u.last_turn, u.calls, u.successes] for t, u in self.usage.items()}}

    @classmethod
    def from_dict(cls, d: dict | None, *, pinned: list[str], budget: int) -> SessionToolCache:  # type: ignore[type-arg]
        """The cache from its stored form, with today's pinned tools and budget."""
        cache = cls(pinned=pinned, budget=budget)
        if d:
            cache.turn, cache.loaded = d.get("turn", 0), d.get("loaded", [])
            cache.usage = {t: _Usage(last_turn=v[0], calls=v[1], successes=v[2]) for t, v in d.get("usage", {}).items()}
        return cache

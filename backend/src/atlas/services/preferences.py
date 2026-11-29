"""A person's speed and cost settings: how many tools the planner sees per request, when a model improves the
descriptions of a server's tools, and how many model tokens one request may use. The server's settings
(ATLAS_TOOL_BUDGET, ATLAS_MAX_TOKENS_PER_RUN) are the defaults; each person can change theirs in the Models screen."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.errors import BadRequest
from atlas.infra.db.repositories import MetaRepo

ENRICH_MODES = ("off", "background", "now")
LIMITS = {"tool_budget": (8, 40), "max_tokens": (20_000, 1_000_000)}


@dataclass
class Preferences:
    tool_budget: int            # tools in the planner's menu per request
    enrich: str                 # off | background | now: when a model writes better tool descriptions
    max_tokens: int             # model tokens in and out per request


class PreferenceService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def defaults(self) -> Preferences:
        """The server's settings, which are everyone's defaults."""
        return Preferences(tool_budget=self.settings.tool_budget, enrich="background",     # the server's own setting
                           max_tokens=self.settings.max_tokens_per_run)

    @staticmethod
    def _key(user_id: str) -> str:
        return f"prefs:{user_id}"

    async def get(self, s: AsyncSession, user_id: str) -> Preferences:
        """This person's settings: their saved choices over the defaults."""
        prefs = self.defaults()
        raw = await MetaRepo(s).get(self._key(user_id))
        if raw:
            try:
                saved = json.loads(raw)
            except ValueError:
                saved = {}
            for k, v in saved.items():
                if hasattr(prefs, k):
                    setattr(prefs, k, v)
        return prefs

    async def put(self, s: AsyncSession, user_id: str, changes: dict[str, Any]) -> Preferences:
        """Change some of this person's settings, checked against the allowed values; the rest stay."""
        prefs = await self.get(s, user_id)
        for k, v in changes.items():
            if v is None:
                continue
            if k == "enrich":
                if v not in ENRICH_MODES:
                    raise BadRequest(f"enrich must be one of {', '.join(ENRICH_MODES)}")
            elif k in LIMITS:
                lo, hi = LIMITS[k]
                default = getattr(self.defaults(), k)
                if not isinstance(v, int) or isinstance(v, bool) or not (lo <= v <= hi or v == default):
                    raise BadRequest(f"{k} must be a whole number from {lo:,} to {hi:,}")
            else:
                raise BadRequest(f"there's no setting called {k}")
            setattr(prefs, k, v)
        await MetaRepo(s).put(self._key(user_id), json.dumps(asdict(prefs)))
        await s.commit()
        return prefs

    def view(self, prefs: Preferences) -> dict[str, Any]:
        """The settings as the app shows them, with the defaults, the allowed ranges and the choices."""
        d = self.defaults()
        limits = {k: [min(lo, getattr(d, k)), max(hi, getattr(d, k))] for k, (lo, hi) in LIMITS.items()}
        return {**asdict(prefs), "defaults": asdict(d), "limits": limits,
                "enrich_modes": list(ENRICH_MODES)}

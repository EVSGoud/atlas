"""Builds a user's PolicyEngine from the database (org rules + their rules + their grants)
and writes back grant changes and the audit trail after each run step."""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import BadRequest
from atlas.domain.policy import Effect, Grant, PolicyEngine, Rule
from atlas.infra.db.repositories import PolicyRepo

RULE_KEYS = {"tool", "effect", "context", "when", "reason"}


def rule_from_dict(d: dict[str, Any], *, layer: str, owner: str | None) -> Rule:
    unknown = set(d) - RULE_KEYS
    if unknown:
        raise BadRequest(f"unknown rule fields: {sorted(unknown)}")
    try:
        rule = Rule(tool=d["tool"], effect=Effect(d["effect"]), layer=layer,  # type: ignore[arg-type]
                    owner=owner, context=d.get("context", "any"), when=d.get("when", {}), reason=d.get("reason", ""))
        from atlas.domain.policy import _condition
        for k, v in rule.when.items():
            _condition(k, v, {})          # validates the condition name
    except (KeyError, ValueError) as e:
        raise BadRequest(f"invalid rule: {e}") from e
    if rule.layer == "user" and rule.effect is Effect.ALLOW and rule.tool.strip() in ("*", "*__*"):
        raise BadRequest("a blanket allow rule is not permitted")
    return rule


class PolicyService:
    async def engine_for(self, s: AsyncSession, user_id: str) -> PolicyEngine:
        repo = PolicyRepo(s, user_id)
        rules = [rule_from_dict(r.rule, layer="org" if r.user_id is None else "user", owner=r.user_id)
                 for r in await repo.rules()]
        engine = PolicyEngine(rules)
        engine.grants = [Grant(user_id=g.user_id, tool=g.tool, lifetime=g.lifetime,  # type: ignore[arg-type]
                               session_id=g.session_id, created=g.created_at) for g in await repo.grants()]
        return engine

    async def flush(self, s: AsyncSession, user_id: str, engine: PolicyEngine) -> None:
        repo = PolicyRepo(s, user_id)
        await repo.replace_grants([{"tool": g.tool, "lifetime": g.lifetime, "session_id": g.session_id}
                                   for g in engine.grants if g.user_id == user_id])
        if engine.audit:
            await repo.add_audit([a for a in engine.audit if a["user"] == user_id])
            engine.audit.clear()

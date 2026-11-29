"""Builds a user's PolicyEngine from the database (org rules + their rules + their grants)
and writes back grant changes and the audit trail after each run step."""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import BadRequest, Forbidden
from atlas.domain.policy import Effect, Grant, PolicyEngine, Rule
from atlas.infra.db.repositories import PolicyRepo

RULE_KEYS = {"tool", "effect", "context", "when", "reason"}


def rule_from_dict(d: dict[str, Any], *, layer: str, owner: str | None) -> Rule:
    """A policy rule from its stored form. BadRequest for unknown fields or values."""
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
    # ---------------------------------------------------------------- the person's rules, as the settings screen shows
    async def rules(self, s: AsyncSession, user_id: str) -> list[dict[str, Any]]:
        """The rules that apply to this person: the organisation's and their own."""
        return [{"id": r.id, "scope": "org" if r.user_id is None else "you", "rule": r.rule}
                for r in await PolicyRepo(s, user_id).rules()]

    async def add_rule(self, s: AsyncSession, user_id: str, rule: dict[str, Any], *, org: bool, admin: bool) -> str:
        """A rule for this person, or (admins) for everyone. Checked before it's saved: a rule that doesn't read
        raises BadRequest."""
        if org and not admin:
            raise Forbidden("only admins can add org-wide rules")
        rule_from_dict(rule, layer="org" if org else "user", owner=None if org else user_id)
        return (await PolicyRepo(s, user_id).add_rule(rule, org=org)).id

    async def delete_rule(self, s: AsyncSession, user_id: str, rule_id: str) -> None:
        """Remove one of this person's rules."""
        await PolicyRepo(s, user_id).delete_rule(rule_id)

    async def decisions(self, s: AsyncSession, user_id: str) -> list[dict[str, Any]]:
        """What the rules decided for this person's tool calls, newest first."""
        return [{"tool": a.tool, "effect": a.effect, "reasons": a.reasons, "context": a.context, "at": a.created_at}
                for a in await PolicyRepo(s, user_id).audit()]

    # ---------------------------------------------------------------- for a run
    async def engine_for(self, s: AsyncSession, user_id: str) -> PolicyEngine:
        """This person's policy engine: the organisation's rules, their own rules, and the grants they've given."""
        repo = PolicyRepo(s, user_id)
        rules = [rule_from_dict(r.rule, layer="org" if r.user_id is None else "user", owner=r.user_id)
                 for r in await repo.rules()]
        engine = PolicyEngine(rules)
        engine.grants = [Grant(user_id=g.user_id, tool=g.tool.split("#")[0], lifetime=g.lifetime,  # type: ignore[arg-type]
                               session_id=g.session_id, created=g.created_at, scope=g.tool.partition("#")[2])
                         for g in await repo.grants()]
        return engine

    async def flush(self, s: AsyncSession, user_id: str, engine: PolicyEngine) -> None:
        """Save what a run changed in the engine: grants given or used up, and the decisions made (the audit)."""
        repo = PolicyRepo(s, user_id)
        await repo.replace_grants([{"tool": g.tool + (f"#{g.scope}" if g.scope else ""), "lifetime": g.lifetime,
                                    "session_id": g.session_id}
                                   for g in engine.grants if g.user_id == user_id])
        if engine.audit:
            await repo.add_audit([a for a in engine.audit if a["user"] == user_id])
            engine.audit.clear()

"""A person's rules for what tools may do without asking."""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, or_, select

from atlas.core.errors import NotFound
from atlas.infra.db import models as m
from atlas.infra.db.repositories._base import _Owned


class PolicyRepo(_Owned):
    async def rules(self) -> list[m.PolicyRow]:
        """The organisation's rules and this person's own."""
        q = select(m.PolicyRow).where(or_(m.PolicyRow.user_id.is_(None), m.PolicyRow.user_id == self.user_id))
        return list((await self.s.execute(q)).scalars())

    async def add_rule(self, rule: dict[str, Any], org: bool = False) -> m.PolicyRow:
        """Add a rule for this person, or for everyone (`org`)."""
        row = m.PolicyRow(user_id=None if org else self.user_id, rule=rule)
        self.s.add(row)
        await self.s.flush()
        return row

    async def delete_rule(self, rule_id: str) -> None:
        """Delete one of this person's rules. Organisation rules can't be deleted this way."""
        row = await self.s.get(m.PolicyRow, rule_id)
        if row is None or row.user_id != self.user_id:      # users can't delete org rules
            raise NotFound("rule not found")
        await self.s.delete(row)

    async def grants(self) -> list[m.GrantRow]:
        """The standing permissions this person has given ("allow for this chat", "always")."""
        return list((await self.s.execute(select(m.GrantRow).where(m.GrantRow.user_id == self.user_id))).scalars())

    async def replace_grants(self, grants: list[dict[str, Any]]) -> None:
        """Replace this person's standing permissions with these."""
        await self.s.execute(delete(m.GrantRow).where(m.GrantRow.user_id == self.user_id))
        self.s.add_all([m.GrantRow(user_id=self.user_id, **g) for g in grants])

    async def add_audit(self, entries: list[dict[str, Any]]) -> None:
        """Record decisions the rules made for this person's tool calls."""
        self.s.add_all([m.AuditRow(user_id=self.user_id, tool=e["tool"], effect=e["effect"],
                                   reasons=e["reasons"], context=e["context"]) for e in entries])

    async def audit(self, limit: int = 100) -> list[m.AuditRow]:
        """The latest decisions the rules made for this person, newest first."""
        q = (select(m.AuditRow).where(m.AuditRow.user_id == self.user_id)
             .order_by(m.AuditRow.id.desc()).limit(limit))
        return list((await self.s.execute(q)).scalars())

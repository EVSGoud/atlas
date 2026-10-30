"""The caller's own permission rules, plus their audit log. Org rules are admin-only."""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import db, scoped
from atlas.domain.models import Principal
from atlas.infra.db.repositories import PolicyRepo
from atlas.services.policies import rule_from_dict

router = APIRouter(prefix="/policies", tags=["policies"])


class RuleBody(BaseModel):
    rule: dict[str, Any]
    org: bool = False


@router.get("")
async def list_rules(p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return [{"id": r.id, "scope": "org" if r.user_id is None else "you", "rule": r.rule}
            for r in await PolicyRepo(s, p.user_id).rules()]


@router.post("", status_code=201)
async def add_rule(body: RuleBody, p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db)) -> dict[str, Any]:
    if body.org and "admin" not in p.scopes:
        from atlas.core.errors import Forbidden
        raise Forbidden("only admins can add org-wide rules")
    rule_from_dict(body.rule, layer="org" if body.org else "user", owner=None if body.org else p.user_id)
    row = await PolicyRepo(s, p.user_id).add_rule(body.rule, org=body.org)
    return {"id": row.id}


@router.delete("/{rule_id}", status_code=204)
async def delete_rule(rule_id: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db)) -> None:
    await PolicyRepo(s, p.user_id).delete_rule(rule_id)


@router.get("/audit")
async def audit(p: Principal = Depends(scoped("settings")), s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return [{"tool": a.tool, "effect": a.effect, "reasons": a.reasons, "context": a.context, "at": a.created_at}
            for a in await PolicyRepo(s, p.user_id).audit()]

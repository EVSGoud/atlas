"""The caller's own permission rules, plus their audit log. Org rules are admin-only."""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import DB, container, scoped
from atlas.container import Container
from atlas.domain.models import Principal

router = APIRouter(prefix="/policies", tags=["policies"])


class RuleBody(BaseModel):
    rule: dict[str, Any]
    org: bool = False


@router.get("")
async def list_rules(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                     c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/policies: the rules that apply to this person (the organisation's and their own)."""
    return await c.policies.rules(s, p.user_id)


@router.post("", status_code=201)
async def add_rule(body: RuleBody, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                   c: Container = Depends(container)) -> dict[str, Any]:
    """POST /v1/policies: add a rule; organisation-wide rules are for admins."""
    return {"id": await c.policies.add_rule(s, p.user_id, body.rule, org=body.org, admin="admin" in p.scopes)}


@router.delete("/{rule_id}", status_code=204)
async def delete_rule(rule_id: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                      c: Container = Depends(container)) -> None:
    """DELETE /v1/policies/{id}: remove one of this person's rules."""
    await c.policies.delete_rule(s, p.user_id, rule_id)


@router.get("/audit")
async def audit(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                c: Container = Depends(container)) -> list[dict[str, Any]]:
    """GET /v1/policies/audit: what the rules decided for this person's tool calls."""
    return await c.policies.decisions(s, p.user_id)

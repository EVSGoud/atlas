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
    return await c.policies.rules(s, p.user_id)


@router.post("", status_code=201)
async def add_rule(body: RuleBody, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                   c: Container = Depends(container)) -> dict[str, Any]:
    return {"id": await c.policies.add_rule(s, p.user_id, body.rule, org=body.org, admin="admin" in p.scopes)}


@router.delete("/{rule_id}", status_code=204)
async def delete_rule(rule_id: str, p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                      c: Container = Depends(container)) -> None:
    await c.policies.delete_rule(s, p.user_id, rule_id)


@router.get("/audit")
async def audit(p: Principal = Depends(scoped("settings")), s: AsyncSession = DB,
                c: Container = Depends(container)) -> list[dict[str, Any]]:
    return await c.policies.decisions(s, p.user_id)

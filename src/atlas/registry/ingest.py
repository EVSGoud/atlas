"""Turn external tool sources (MCP servers, OpenAPI specs) into ToolCards.

MCP is used only here (to list tools) and in the MCP adapter (to call them).
"""
from __future__ import annotations

from typing import Any

from atlas.guardrails.poisoning import scan_tool_description
from atlas.models import Binding, Risk, ToolCard
from atlas.registry.catalog import Catalog, namespaced

_RISK_HINTS = [
    (("delete", "remove", "destroy", "drop", "purge"), Risk.DESTRUCTIVE),
    (("pay", "charge", "transfer", "purchase", "refund"), Risk.FINANCIAL),
    (("send", "post", "publish", "reply", "invite", "share"), Risk.SEND),
    (("create", "update", "edit", "add", "move", "write", "set"), Risk.WRITE),
]


def infer_risk(name: str, description: str) -> Risk:
    text = f"{name} {description}".lower()
    for words, risk in _RISK_HINTS:
        if any(w in text for w in words):
            return risk
    return Risk.READ


class IngestReport(dict):
    """{'added': [...], 'rejected': [{'name':..., 'reasons': [...]}]}"""


def ingest_mcp_tools(
    catalog: Catalog, *, owner: str, app: str, server_id: str,
    tools: list[dict[str, Any]], auth_ref: str | None = None,
) -> IngestReport:
    """`tools` is the result of MCP `tools/list` (name, description, inputSchema).

    Each tool is safety-scanned; suspicious ones are rejected, the rest are added
    to the owner's private catalog. Risk is inferred and should be confirmed by the user.
    """
    report = IngestReport(added=[], rejected=[])
    for t in tools:
        name, desc = t.get("name", ""), t.get("description", "") or ""
        findings = scan_tool_description(name, desc, t.get("inputSchema") or {})
        if findings:
            report["rejected"].append({"name": name, "reasons": findings})
            continue
        card = ToolCard(
            name=namespaced(app, name), app=app, description=desc, owner=owner,
            input_schema=t.get("inputSchema") or {"type": "object", "properties": {}},
            risk=infer_risk(name, desc),
            binding=Binding(kind="mcp", server_id=server_id, original_name=name, auth_ref=auth_ref),
        )
        catalog.add(card)
        report["added"].append(card.name)
    return report


def ingest_openapi(catalog: Catalog, *, owner: str, app: str, spec: dict[str, Any],
                   base_url: str, auth_ref: str | None = None) -> list[str]:
    """Minimal OpenAPI 3 ingestion: one ToolCard per operation with an operationId."""
    added = []
    for path, ops in (spec.get("paths") or {}).items():
        for method, op in ops.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete") or "operationId" not in op:
                continue
            desc = op.get("summary") or op.get("description") or op["operationId"]
            if scan_tool_description(op["operationId"], desc, {}):
                continue
            props: dict[str, Any] = {}
            for p in op.get("parameters", []):
                props[p["name"]] = p.get("schema", {"type": "string"})
            body = (op.get("requestBody") or {}).get("content", {}).get("application/json", {})
            props.update((body.get("schema") or {}).get("properties", {}))
            card = ToolCard(
                name=namespaced(app, op["operationId"]), app=app, description=desc, owner=owner,
                input_schema={"type": "object", "properties": props},
                risk=infer_risk(op["operationId"], desc),
                binding=Binding(
                    kind="http", endpoint=base_url.rstrip("/") + path, method=method.upper(),
                    arg_placement="query" if method.lower() == "get" else "body", auth_ref=auth_ref,
                ),
            )
            catalog.add(card)
            added.append(card.name)
    return added

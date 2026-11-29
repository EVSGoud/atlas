"""Import ACI.dev's integration catalog (Apache 2.0, github.com/aipotheosis-labs/aci) as Atlas tools.

ACI describes each app in `apps/<app>/app.json` (auth scheme) and `apps/<app>/functions.json`
(one entry per function). About 98% of functions are declarative REST calls (method, server
URL, path, and parameters grouped into path / query / header / body), so Atlas calls the
vendor's API directly with its own HTTP adapter and the user's credentials. ACI's server is
not involved. The rest are "connector" functions (custom code inside ACI) and are skipped.

Each function becomes one shared catalog card:
    name        GITHUB__LIST_STARGAZERS -> github__list_stargazers
    arguments   the parameters ACI marks visible, flattened; hidden ones keep their defaults
    risk        from the HTTP method, then name hints (send, delete, pay…); payment apps are
                financial, which the policy engine denies by default
    auth        the app's scheme (API key header/query, OAuth bearer); auth_ref = app name, so a
                missing credential triggers the usual "connect <app>" pause
Descriptions are scanned for tool poisoning before anything is stored.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from atlas.domain.guardrails.poisoning import scan_tool_description
from atlas.domain.models import Binding, Risk, SagaSpec, SagaType, ToolCard
from atlas.services.onboarding import infer_risk

SECTIONS = ("path", "query", "header", "body")
PAYMENT_APPS = {"stripe", "paddle"}


@dataclass
class ImportReport:
    cards: list[ToolCard] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)      # (function, why)
    apps: list[str] = field(default_factory=list)
    providers: list[dict[str, Any]] = field(default_factory=list)     # OAuth sign-in endpoints per app


def oauth_provider(app: str, app_json: dict[str, Any]) -> dict[str, Any] | None:
    """Sign-in endpoints and default scopes from the app's oauth2 scheme (ACI's client ids are
    template placeholders, so the operator supplies their own client)."""
    s = (app_json.get("security_schemes") or {}).get("oauth2")
    if not s or not s.get("authorize_url") or not s.get("access_token_url"):
        return None
    extra: dict[str, Any] = {}
    if "accounts.google.com" in s["authorize_url"]:
        extra = {"access_type": "offline", "prompt": "consent"}       # Google only issues refresh tokens this way
    return {"auth_ref": app, "display_name": app_json.get("display_name", app), "authorize_url": s["authorize_url"],
            "token_url": s["access_token_url"], "refresh_url": s.get("refresh_token_url") or s["access_token_url"],
            "scopes": str(s.get("scope") or ""), "extra": extra}


def humanize(function_name: str) -> str:
    """GITHUB__LIST_STARGAZERS -> 'list stargazers'."""
    return function_name.split("__", 1)[-1].replace("_", " ").lower()


def risk_for(app: str, method: str, name: str, description: str) -> Risk:
    """An imported tool's risk: from its HTTP method, then its name (payment apps are financial)."""
    method = method.upper()
    if method == "GET":
        return Risk.READ
    if method == "DELETE":
        return Risk.DESTRUCTIVE
    hinted = infer_risk(humanize(name), "", Risk.WRITE)
    if app in PAYMENT_APPS and hinted is not Risk.DESTRUCTIVE:
        return Risk.FINANCIAL
    return hinted if hinted is not Risk.READ else Risk.WRITE      # a non-GET call changes something


def auth_scheme(app_json: dict[str, Any]) -> dict[str, Any] | None:
    """How an ACI app signs requests (OAuth, or an API key in a header or query), or None."""
    schemes = app_json.get("security_schemes") or {}
    if "oauth2" in schemes:
        s = schemes["oauth2"]
        return {"type": "oauth2", "location": s.get("location", "header"), "name": s.get("name", "Authorization"),
                "prefix": s.get("prefix", "Bearer")}
    if "api_key" in schemes:
        s = schemes["api_key"]
        return {"type": "api_key", "location": s.get("location", "header"), "name": s.get("name", "X-Api-Key"),
                "prefix": s.get("prefix")}
    for kind in ("http_bearer", "http_basic"):
        if kind in schemes:
            return {"type": kind, "location": "header", "name": "Authorization",
                    "prefix": "Bearer" if kind == "http_bearer" else "Basic"}
    return None                                            # no_auth


def flatten(parameters: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str], dict[str, dict[str, Any]]]:
    """ACI's sectioned schema -> (flat JSON schema the planner sees, arg -> section, hidden fixed args)."""
    props: dict[str, Any] = {}
    required: list[str] = []
    sections: dict[str, str] = {}
    fixed: dict[str, dict[str, Any]] = {}
    top_visible = set(parameters.get("visible", []))
    for sec in SECTIONS:
        spec = (parameters.get("properties") or {}).get(sec)
        if not spec:
            continue
        visible = set(spec.get("visible", [])) if sec in top_visible else set()
        sec_required = set(spec.get("required", []))
        for pname, pschema in (spec.get("properties") or {}).items():
            if pname in visible:
                key = pname if pname not in sections else f"{sec}_{pname}"     # same name in two sections
                props[key] = {k: v for k, v in pschema.items() if k != "visible"}
                sections[key] = sec
                if pname in sec_required:
                    required.append(key)
            elif "default" in pschema:
                fixed.setdefault(sec, {})[pname] = pschema["default"]
            elif pname in sec_required:
                raise ValueError(f"hidden required parameter {sec}.{pname} has no default")
    return {"type": "object", "properties": props, "required": required}, sections, fixed


def cards_from_app(app_json: dict[str, Any], functions: list[dict[str, Any]], report: ImportReport) -> None:
    """Tool cards for an ACI app's active, public REST functions, added to the report (others are skipped with the reason)."""
    app = app_json["name"].lower()
    scheme = auth_scheme(app_json)
    for fn in functions:
        name = fn.get("name", "")
        if not fn.get("active", True) or fn.get("visibility", "public") != "public":
            report.skipped.append((name, "inactive or private"))
            continue
        if fn.get("protocol") != "rest":
            report.skipped.append((name, f"{fn.get('protocol')} function runs inside ACI's server"))
            continue
        pd = fn.get("protocol_data") or {}
        try:
            schema, sections, fixed = flatten(fn.get("parameters") or {})
        except ValueError as e:
            report.skipped.append((name, str(e)))
            continue
        description = str(fn.get("description", "")).strip()
        issues = scan_tool_description(name, description, schema)
        if issues:
            report.skipped.append((name, "poisoning scan: " + "; ".join(issues)))
            continue
        method = str(pd.get("method", "GET")).upper()
        risk = risk_for(app, method, name, description)
        tool = re.sub(r"[^a-z0-9_]", "_", name.split("__", 1)[-1].lower())
        report.cards.append(ToolCard(
            name=f"{app}__{tool}", app=app, description=f"{description} ({app_json.get('display_name', app)})",
            capabilities=[humanize(name)], tags=[str(t) for t in fn.get("tags", [])][:8], input_schema=schema,
            risk=risk, source="catalog",
            binding=Binding(kind="http", endpoint=str(pd.get("server_url", "")).rstrip("/") + str(pd.get("path", "")),
                            method=method, arg_placement="sections", arg_sections=sections, fixed_args=fixed,
                            auth_ref=app if scheme else None, auth_scheme=scheme, idempotent=method == "GET",
                            saga=SagaSpec(type=SagaType.NONE if method == "GET" else SagaType.PIVOT))))
    report.apps.append(app)
    provider = oauth_provider(app, app_json)
    if provider:
        report.providers.append(provider)


def load(apps_dir: Path, only: set[str] | None = None) -> ImportReport:
    """Read ACI's `backend/apps` folder (data only; nothing from it is executed)."""
    report = ImportReport()
    for app_dir in sorted(p for p in apps_dir.iterdir() if p.is_dir()):
        if only and app_dir.name.lower() not in only:
            continue
        app_file, fn_file = app_dir / "app.json", app_dir / "functions.json"
        if not (app_file.is_file() and fn_file.is_file()):
            continue
        app_json = json.loads(app_file.read_text(encoding="utf-8"))
        if not app_json.get("active", True) or app_json.get("visibility", "public") != "public":
            continue
        cards_from_app(app_json, json.loads(fn_file.read_text(encoding="utf-8")), report)
    return report

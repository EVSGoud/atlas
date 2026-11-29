"""The official MCP Registry (registry.modelcontextprotocol.io): finding servers, and how to run or reach each one.

An entry (server.json) lists ways to use a server: `remotes` (an address) and `packages` (a program to run, from npm,
PyPI or a container image). Each way becomes an option the person can pick. For a package, Atlas builds the command
itself, pinned to the exact version, from the entry's own arguments; whatever the entry leaves to the person (a
folder to share, an API key) is asked for. The finished command is shown to the person before anything runs
(api/v1/tools.py), as the registry's own schema asks of clients, and it never goes through a shell.

Anyone can publish to the registry under a namespace they prove they own (a GitHub account, a domain), so an entry
is someone's claim, not a review: the person sees whose it is and where its code lives.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from atlas.core.errors import BadRequest, NotFound

REGISTRY_URL = "https://registry.modelcontextprotocol.io"
RUNNERS = {"npm": "npx", "pypi": "uvx", "oci": "docker"}
NOT_RUNNABLE = {"nuget": "a .NET package (dnx), which Atlas can't run yet",
                "mcpb": "an MCP bundle file, which Atlas can't run yet"}
_VAR = re.compile(r"\{([A-Za-z0-9_.-]+)\}")


class Registry:
    def __init__(self, base_url: str = REGISTRY_URL, http: httpx.AsyncClient | None = None) -> None:
        self.base = base_url.rstrip("/")
        self.http = http or httpx.AsyncClient(timeout=20)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            r = await self.http.get(self.base + path, params=params)
        except httpx.HTTPError as e:
            raise BadRequest(f"couldn't reach the MCP Registry: {type(e).__name__}") from e
        if r.status_code == 404:
            raise NotFound("the MCP Registry has no server by that name")
        if r.status_code >= 400:
            raise BadRequest(f"the MCP Registry answered {r.status_code}")
        return r.json()

    async def search(self, q: str, limit: int = 30, scan: int = 200) -> list[dict[str, Any]]:
        """The best matches first. The registry answers in name order (so "fetch" starts with a page of ai.*
        servers and has the reference one last); up to `scan` matches are read and ranked here."""
        found: list[dict[str, Any]] = []
        cursor = None
        while len(found) < scan:
            params: dict[str, Any] = {"search": q, "limit": 100, "version": "latest"}
            if cursor:
                params["cursor"] = cursor
            data = await self._get("/v0/servers", params)
            found += [offer(x.get("server") or {}, x.get("_meta") or {}) for x in data.get("servers") or []]
            cursor = (data.get("metadata") or {}).get("nextCursor")
            if not cursor:
                break
        live = [o for o in found if o["status"] == "active"]
        return sorted(live, key=lambda o: -rank(o, q))[:limit]

    async def entry(self, name: str) -> dict[str, Any]:
        """A server's latest entry in the registry."""
        data = await self._get(f"/v0/servers/{quote(name, safe='')}/versions/latest")
        return data.get("server") or data


def offer(server: dict[str, Any], meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """An entry as the person sees it: who published it, where its code is, and the ways to use it."""
    name = str(server.get("name") or "")
    official = ((meta or {}).get("io.modelcontextprotocol.registry/official") or {})
    return {"name": name, "title": server.get("title") or name.rsplit("/", 1)[-1],
            "publisher": name.split("/", 1)[0] if "/" in name else "",
            "description": str(server.get("description") or "")[:500], "version": server.get("version"),
            "repository": (server.get("repository") or {}).get("url"), "website": server.get("websiteUrl"),
            "status": official.get("status", "active"), "suggested_app": suggested_app(name),
            "options": options(server)}


REFERENCE = "io.github.modelcontextprotocol"       # the MCP project's own servers


def rank(o: dict[str, Any], q: str) -> int:
    """How well a registry server fits a search: the reference servers first, then name matches, then ones with their
    code linked."""
    q = q.lower().strip()
    last = o["name"].rsplit("/", 1)[-1].lower()
    score = 100 if o["publisher"] == REFERENCE else 0
    score += 40 if o["suggested_app"] == re.sub(r"[^a-z0-9]+", "_", q) else 20 if q in last else 0
    score += 10 if o["repository"] else 0
    score += 5 if any(not w.get("why_not") for w in o["options"]) else 0
    return score


def suggested_app(name: str) -> str:
    """A short app name for the person to keep or change: io.github.acme/notes-mcp -> notes."""
    last = name.rsplit("/", 1)[-1].lower()
    last = re.sub(r"(^|[-_.])(mcp|server|mcp-server|server-mcp)(?=$|[-_.])", "", last)
    word = re.sub(r"[^a-z0-9]+", "_", last).strip("_")
    if not word:                                       # ai.clawfetch/mcp: the publisher's own name says it
        word = re.sub(r"[^a-z0-9]+", "_", name.split("/", 1)[0].rsplit(".", 1)[-1].lower()).strip("_") or "server"
    return (word if word[0].isalpha() else f"s_{word}")[:32]


def options(server: dict[str, Any]) -> list[dict[str, Any]]:
    """The ways a registry server can be used here: each remote address and each package, with what's still needed and
    why one can't be used."""
    out = []
    for i, r in enumerate(server.get("remotes") or []):
        o: dict[str, Any] = {"id": f"remote:{i}", "kind": "remote", "url": r.get("url"), "transport": r.get("type")}
        needs = [h for h in r.get("headers") or [] if h.get("isRequired") and not h.get("value")]
        if r.get("type") != "streamable-http":
            o["why_not"] = "an older kind of connection (SSE) that Atlas doesn't use"
        elif _VAR.search(str(r.get("url") or "")):
            o["why_not"] = "its address has parts to fill in, which Atlas can't do yet"
        elif needs:
            o["why_not"] = f"it needs a {needs[0].get('name')} header, which Atlas can't send yet"
        out.append(o)
    for i, p in enumerate(server.get("packages") or []):
        kind = p.get("registryType")
        o = {"id": f"package:{i}", "kind": "local", "package": p.get("identifier"), "registry": kind,
             "version": p.get("version"), "runs_with": RUNNERS.get(str(kind))}
        if (p.get("transport") or {}).get("type") != "stdio":
            o["why_not"] = "this package serves over the network instead of running for Atlas directly"
        elif kind not in RUNNERS:
            o["why_not"] = NOT_RUNNABLE.get(str(kind), f"a {kind} package, which Atlas can't run")
        else:
            try:
                command, inputs = build_command(p, {})
                o |= {"command": command, "inputs": inputs, "env": _env_inputs(p)}
            except ValueError as e:
                o["why_not"] = str(e)
        out.append(o)
    return out


def _env_inputs(p: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"name": e.get("name"), "description": e.get("description") or "", "required": bool(e.get("isRequired")),
             "secret": bool(e.get("isSecret")), "default": e.get("default") or ""}
            for e in p.get("environmentVariables") or [] if not e.get("value")]


def _arg(a: dict[str, Any], key: str, given: dict[str, str], needs: list[dict[str, Any]]) -> list[str]:
    """One argument on the command line, or what the person has to fill in for it."""
    value = a.get("value")
    if value is None:
        value = given.get(key) or a.get("default")
    if value is None:
        if a.get("isRequired"):
            needs.append({"key": key, "label": a.get("description") or a.get("valueHint") or a.get("name") or "a value",
                          "hint": a.get("valueHint") or "", "format": a.get("format") or "string", "required": True})
            return [f"<{a.get('valueHint') or a.get('name') or 'value'}>"]
        return []                                               # optional and unset: left off
    value = str(value)
    for var in _VAR.findall(value):                             # {name} parts of a fixed value, filled from inputs
        spec = (a.get("variables") or {}).get(var) or {}
        got = given.get(f"{key}.{var}") or spec.get("default")
        if got is None:
            needs.append({"key": f"{key}.{var}", "label": spec.get("description") or var, "hint": var,
                          "format": spec.get("format") or "string", "required": True})
            got = f"<{var}>"
        value = value.replace("{" + var + "}", str(got))
    return [f"{a['name']}={value}"] if a.get("type") == "named" else [value]


def build_command(p: dict[str, Any], given: dict[str, str]) -> tuple[list[str], list[dict[str, Any]]]:
    """The command that runs this package at its exact version, and what's still to be filled in (each unfilled part
    shows as <hint> in the command)."""
    kind, ident, version = p.get("registryType"), str(p.get("identifier") or ""), str(p.get("version") or "")
    if not ident or not version:
        raise ValueError("the entry doesn't say which package or version to run")
    needs: list[dict[str, Any]] = []
    runtime = [x for j, a in enumerate(p.get("runtimeArguments") or []) for x in _arg(a, f"runtime:{j}", given, needs)]
    args = [x for j, a in enumerate(p.get("packageArguments") or []) for x in _arg(a, f"arg:{j}", given, needs)]
    if kind == "npm":
        head = ["npx", *(runtime or ["-y"]), f"{ident}@{version}"]
    elif kind == "pypi":
        head = ["uvx", *runtime, f"{ident}=={version}"]
    elif kind == "oci":
        env = [x for e in p.get("environmentVariables") or [] for x in ("-e", str(e.get("name")))]
        image = ident if ":" in ident.rsplit("/", 1)[-1] else f"{ident}:{version}"
        head = ["docker", "run", "-i", "--rm", *env, *runtime, image]
    else:
        raise ValueError(NOT_RUNNABLE.get(str(kind), f"a {kind} package, which Atlas can't run"))
    return head + args, needs


def environment(p: dict[str, Any], given: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """The variables the program gets: fixed ones from the entry, the rest from the person. Returns what's missing."""
    env, missing = {}, []
    for e in p.get("environmentVariables") or []:
        name = str(e.get("name") or "")
        value = e.get("value") or given.get(name) or e.get("default")
        if value:
            env[name] = str(value)
        elif e.get("isRequired"):
            missing.append(name)
    return env, missing

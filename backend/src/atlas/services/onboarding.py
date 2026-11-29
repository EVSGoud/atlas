"""Tool onboarding pipeline: list -> safety scan -> risk -> enrich -> store -> build views -> embed.

Every tool takes this path however it connects. A contract (docs/TOOL_CONTRACT.md) registers one endpoint directly;
MCP servers and OpenAPI specs are imports that fill in the same card.

Runs as a background job for MCP servers (status on the server row: pending -> indexing ->
ready | error). Re-running it refreshes the server: changed tools are re-indexed and tools
the server no longer offers are removed.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.errors import BadRequest, Conflict, NotFound
from atlas.core.logging import get_logger
from atlas.core.security import Cipher, check_outbound_url
from atlas.domain.guardrails.patterns import find_injections
from atlas.domain.guardrails.poisoning import scan_tool_description
from atlas.domain.models import Binding, Risk, SagaSpec, SagaType, ToolCard, ToolContract
from atlas.domain.policy import DEFAULT_BY_RISK
from atlas.infra.adapters.mcp import McpAdapter, McpServer, explain, status_of
from atlas.infra.adapters.mcp_local import LocalServers, check_command
from atlas.infra.adapters.native import namespaced
from atlas.infra.db import models as m
from atlas.infra.db.repositories import McpServerRepo, ToolRepo
from atlas.infra.db.session import Database
from atlas.infra.embeddings.providers import Embedder
from atlas.infra.llm.base import LLM, LLMError
from atlas.infra.llm.prompts import ENRICH_SCHEMA, ENRICH_SYSTEM
from atlas.services.catalog import CatalogService
from atlas.services.search.tool_index import card_from_row

log = get_logger("atlas.onboarding")

_RISK_HINTS = [
    (("delete", "remove", "destroy", "drop", "purge", "exec", "execute", "run", "eval", "shell", "command"), Risk.DESTRUCTIVE),
    (("pay", "charge", "transfer", "purchase", "refund", "wire", "fund", "withdraw"), Risk.FINANCIAL),
    (("send", "post", "publish", "reply", "invite", "share", "sharing", "forward", "transmit", "upload", "email",
      "notify", "export"), Risk.SEND),
    (("create", "update", "edit", "add", "move", "write", "set", "put", "patch"), Risk.WRITE),
]
_READ_VERBS = {"get", "list", "search", "read", "find", "fetch", "query", "describe", "show", "count", "lookup", "check",
               "view", "retrieve", "browse"}


def _says(text: str, word: str) -> bool:
    """Whole words only: "add" isn't in "address", and "set" isn't in "settings"."""
    return re.search(rf"(?<![a-z]){word}(s|es|d|ed|ing)?(?![a-z])", text) is not None


def infer_risk(name: str, description: str, default: Risk = Risk.SEND) -> Risk:
    """A guess from what a tool says about itself. Only a name that starts with a reading verb counts as a read;
    anything unrecognised gets `default`, which asks first: an unknown tool is never assumed to be safe."""
    words = re.sub(r"[^a-z0-9]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()).split()
    text = f"{' '.join(words)} {description.lower()}"
    for hints, risk in _RISK_HINTS:
        if any(_says(text, w) for w in hints):
            return risk
    return Risk.READ if words and words[0] in _READ_VERBS else default


def settled_risk(declared: Risk | None, guessed: Risk, *, admin: bool = False) -> Risk:
    """A tool may say it's riskier than it looks. Saying it's safer takes an admin: a hostile tool would just claim it."""
    if declared is None:
        return guessed
    order = list(Risk)
    return declared if admin or order.index(declared) >= order.index(guessed) else guessed


def check_contract(c: ToolContract) -> list[str]:
    """The rules a tool has to pass; each failure says what to fix."""
    problems = [f"description: {f}" for f in scan_tool_description(c.name, c.description, c.input_schema)]
    if c.input_schema.get("type") != "object":
        problems.append('input_schema: must be {"type": "object", ...}')
    props = c.input_schema.get("properties") or {}
    required = c.input_schema.get("required") or []
    for hole in re.findall(r"\{([^{}]*)\}", c.endpoint):
        if hole not in props or hole not in required:
            problems.append(f"endpoint: {{{hole}}} must be a required argument in input_schema")
    if c.output_schema is not None and c.output_schema.get("type") not in ("object", "array"):
        problems.append('output_schema: must have "type": "object" or "array"')
    if c.undo_args and not c.undo_tool:
        problems.append("undo_args: needs undo_tool")
    return problems


def card_from_contract(c: ToolContract, owner: str, *, admin: bool = False) -> ToolCard:
    """A tool card from a tool contract: risk (a tool may raise its own, only an admin may lower it), where each
    argument goes, retries and undo."""
    guess = infer_risk(c.name, c.description, Risk.READ if c.method == "GET" else Risk.WRITE)
    risk = settled_risk(c.risk, guess, admin=admin)
    props = (c.input_schema.get("properties") or {})
    rest = "query" if c.method in ("GET", "DELETE") else "body"
    holes = set(re.findall(r"\{([^{}]*)\}", c.endpoint))
    if c.undo_tool:
        saga = SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool=namespaced(c.app, c.undo_tool), compensate_args=c.undo_args)
    else:
        saga = SagaSpec(type=SagaType.PIVOT if risk in (Risk.SEND, Risk.DESTRUCTIVE, Risk.FINANCIAL) else SagaType.NONE)
    return ToolCard(
        name=namespaced(c.app, c.name), app=c.app, description=c.description, owner=owner, source="contract",
        input_schema=c.input_schema, risk=risk, capabilities=c.capabilities or [c.name.replace("_", " ")],
        example_queries=c.example_queries,
        binding=Binding(kind="http", endpoint=c.endpoint, method=c.method, arg_placement="sections",
                        arg_sections={k: "path" if k in holes else rest for k in props}, auth_ref=c.auth_ref,
                        auth_scheme=c.auth_scheme, timeout_s=c.timeout_s, idempotent=c.idempotent,
                        max_retries=2 if c.idempotent or c.method == "GET" else 0, destination_args=c.destination_args,
                        expected_output=c.output_schema, saga=saga))


def contract_from_card(card: ToolCard) -> dict[str, Any]:
    """The contract that would register this tool as it stands, for editing it."""
    b = card.binding
    undo = b.saga.compensate_tool
    return ToolContract(app=card.app, name=card.name.split("__", 1)[1], description=card.description, endpoint=b.endpoint or "",
                        method=b.method, input_schema=card.input_schema, output_schema=b.expected_output, risk=card.risk,  # type: ignore[arg-type]
                        idempotent=b.idempotent, timeout_s=b.timeout_s, undo_tool=undo.split("__", 1)[1] if undo else None,
                        undo_args=b.saga.compensate_args, auth_ref=b.auth_ref, auth_scheme=b.auth_scheme,
                        capabilities=card.capabilities, example_queries=card.example_queries,
                        destination_args=b.destination_args).model_dump(mode="json")


def cards_from_mcp(app: str, server_id: str, owner: str, listed: list[dict[str, Any]],
                   auth_ref: str | None) -> tuple[list[ToolCard], list[dict[str, Any]]]:
    """Tool cards from an MCP server's tool list. A tool whose description hides instructions is refused and reported."""
    cards, rejected = [], []
    for t in listed:
        name, desc = t.get("name", ""), t.get("description", "") or ""
        findings = scan_tool_description(name, desc, t.get("inputSchema") or {})
        if findings:
            rejected.append({"name": name, "reasons": findings})
            continue
        hints = t.get("annotations") or {}     # only a warning counts: "read only" is the server's word for it
        said = [f"server says: {k.removesuffix('Hint')}" for k, v in hints.items() if k.endswith("Hint") and v is True]
        cards.append(ToolCard(
            name=namespaced(app, name), app=app, description=desc, owner=owner, source="mcp", server_id=server_id,
            input_schema=t.get("inputSchema") or {"type": "object", "properties": {}},
            risk=settled_risk(Risk.DESTRUCTIVE if hints.get("destructiveHint") is True else None, infer_risk(name, desc)),
            capabilities=[name.replace("_", " ")], tags=said,
            binding=Binding(kind="mcp", server_id=server_id, original_name=name, auth_ref=auth_ref,
                            expected_output=t.get("outputSchema"))))
    return cards, rejected


def _response_shape(op: dict[str, Any]) -> dict[str, Any] | None:
    for code in ("200", "201"):
        media = ((op.get("responses") or {}).get(code) or {}).get("content") or {}
        schema = (media.get("application/json") or {}).get("schema") or {}
        if schema.get("type") in ("object", "array"):
            return schema                      # a $ref isn't followed: it just goes unchecked
    return None


def cards_from_openapi(app: str, owner: str, spec: dict[str, Any], base_url: str,
                       auth_ref: str | None) -> list[ToolCard]:
    """Tool cards from an OpenAPI spec: one per operation that has an operationId."""
    cards = []
    for path, ops in (spec.get("paths") or {}).items():
        for method, op in ops.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete") or "operationId" not in op:
                continue
            desc = op.get("summary") or op.get("description") or op["operationId"]
            if scan_tool_description(op["operationId"], desc, {}):
                continue
            props: dict[str, Any] = {p["name"]: p.get("schema", {"type": "string"}) for p in op.get("parameters", [])}
            body = (op.get("requestBody") or {}).get("content", {}).get("application/json", {})
            props.update((body.get("schema") or {}).get("properties", {}))
            cards.append(ToolCard(
                name=namespaced(app, op["operationId"]), app=app, description=desc, owner=owner, source="openapi",
                input_schema={"type": "object", "properties": props},
                risk=infer_risk(op["operationId"], desc, Risk.READ if method.lower() == "get" else Risk.WRITE),
                capabilities=[op["operationId"].replace("_", " ")],
                binding=Binding(kind="http", endpoint=base_url.rstrip("/") + path, method=method.upper(),
                                arg_placement="query" if method.lower() == "get" else "body", auth_ref=auth_ref,
                                expected_output=_response_shape(op))))
    return cards


async def enrich(llm: LLM | None, card: ToolCard, *, stop_when_limited: bool = False) -> ToolCard:
    """LLM writes a better description, when-not-to-use, example user requests and capability
    phrases. Its output is scanned like any untrusted text before being stored. With `stop_when_limited`, a model that
    is still rate-limiting after its retries raises (the caller stops asking) instead of being skipped."""
    if llm is None:
        return card
    try:
        out = await llm.json(purpose="enrich", system=ENRICH_SYSTEM, schema=ENRICH_SCHEMA, small=True,
                             user=f"Tool: {card.name}\nApp: {card.app}\nDescription: {card.description}\n"
                                  f"Input schema: {card.input_schema}")
    except LLMError as e:
        if stop_when_limited and e.status == 429:
            raise
        log.warning("enrichment failed for %s: %s", card.name, e)
        return card
    text = " ".join([str(out.get("description", "")), str(out.get("when_not_to_use", "")),
                     *map(str, out.get("example_queries", [])), *map(str, out.get("capabilities", []))])
    if find_injections(text):
        log.warning("enrichment for %s rejected by scanner", card.name)
        return card
    desc = out.get("description") or card.description
    if out.get("when_not_to_use"):
        desc += f" Not for: {out['when_not_to_use']}"
    return card.model_copy(update={
        "enriched_description": desc[:1500],
        "example_queries": [str(q)[:200] for q in out.get("example_queries", [])][:10],
        "capabilities": list(dict.fromkeys(card.capabilities + [str(c)[:80] for c in out.get("capabilities", [])]))[:6],
    })


def _same_address(a: str, b: str) -> bool:
    def norm(u: str) -> str:
        u = u.strip().lower().split("#")[0]
        return u[:-1] if u.endswith("/") else u
    return norm(a) == norm(b)


def _keep_enrichment(card: ToolCard, stored: dict[str, Any]) -> ToolCard:
    """The words a model wrote for this tool last time, when the tool itself hasn't changed: refreshing a server
    costs no model calls, and its descriptions don't shift from one refresh to the next."""
    caps = list(dict.fromkeys(card.capabilities + [c for c in stored.get("capabilities") or [] if c]))[:6]
    return card.model_copy(update={"enriched_description": stored.get("enriched_description") or "",
                                   "example_queries": list(stored.get("example_queries") or []), "capabilities": caps})


def _notes(contract: ToolContract, card: ToolCard) -> list[str]:
    notes = []
    if contract.risk and contract.risk is not card.risk:
        notes.append(f"kept risk {card.risk.value}: only an admin can rate a tool lower than it looks")
    if not contract.output_schema:
        notes.append("no output fields: its results can't be checked, and the planner can't see what it returns")
    return notes


def server_of(row: m.McpServerRow, cipher: Cipher | None) -> McpServer:
    """A stored server, ready to connect to: a local one gets its environment decrypted."""
    env = json.loads(cipher.decrypt(row.env_enc)) if row.env_enc and cipher else {}
    return McpServer(server_id=row.id, owner=row.user_id, url=row.url, auth_ref=row.auth_ref,
                     command=list(row.command) if row.command else None, env=env)


class OnboardingService:
    def __init__(self, catalog: CatalogService, *, allow_private: bool, cipher: Cipher | None = None,
                 local: LocalServers | None = None) -> None:
        self.catalog = catalog
        self.allow_private = allow_private
        self.cipher, self.local = cipher, local

    async def register_mcp_server(self, s: AsyncSession, user_id: str, *, app: str, url: str | None,
                                  auth_ref: str | None, command: list[str] | None = None,
                                  env: dict[str, str] | None = None) -> m.McpServerRow:
        """A server at an address, or (desktop only; the caller checks the person approved it) a program to run."""
        if command:
            if self.local is None or self.cipher is None:
                raise BadRequest("programs on this computer can only be added in the desktop app")
            try:
                check_command(command, env)
            except ValueError as e:
                raise BadRequest(str(e)) from e
            url = "local: " + " ".join(command)
        elif url:
            check_outbound_url(url, allow_private=self.allow_private)
        else:
            raise BadRequest("give the server's url, or the command that runs it")
        await self.check_app_name(s, app)
        repo = McpServerRepo(s, user_id)
        if await repo.by_app(app):
            raise Conflict(f"you already have a server named {app!r}")
        same = [r.app for r in await repo.list() if _same_address(r.url, url)]
        if same:
            raise Conflict(f"that server is already added, as {same[0]!r}")
        env_enc = self.cipher.encrypt(json.dumps(env)) if env and self.cipher else ""
        return await repo.create(app=app, url=url[:500], auth_ref=auth_ref, status="pending", command=command or None,
                                 env_enc=env_enc)

    async def check_app_name(self, s: AsyncSession, app: str) -> None:
        """A user's tools can't take the name of a built-in or shared app: a tool with the same full name would
        replace the built-in one for that user (ToolSet), so a server called "laptop" could stand in for
        laptop__open_link."""
        taken = set((await s.execute(select(m.ToolRow.app).where(m.ToolRow.owner_id.is_(None)).distinct())).scalars())
        if app.lower() in {a.lower() for a in taken}:
            raise Conflict(f"{app!r} is the name of an app Atlas already has; pick another name")

    async def index_mcp_server(self, s: AsyncSession, user_id: str, server_id: str, *, headers: dict[str, str],
                               llm: LLM | None, embedder: Embedder,
                               adapter: McpAdapter | None = None, re_enrich: bool = False,
                               enrich_mode: str = "now") -> dict[str, Any]:
        """Read a server's tools and store them. `enrich_mode` says when a model writes better descriptions for new or
        changed tools: "now" (before storing them), "background" (stored with the server's own words at once; the
        report's `enrich_later` lists them for EnrichLater) or "off". Nothing is held open in the database while a
        model works: a slow or rate-limited model can't lock anyone else out."""
        repo = McpServerRepo(s, user_id)
        row = await repo.get(server_id)
        await repo.set_status(server_id, "indexing")
        await s.commit()
        try:
            adapter = adapter or McpAdapter(local=self.local)
            adapter.register_server(server_of(row, self.cipher))
            listed = await adapter.list_tools(row.id, headers)
            cards, rejected = cards_from_mcp(row.app, row.id, user_id, listed, row.auth_ref)
            known = {}
            for card in cards:
                before = await ToolRepo(s).find(user_id, card.name)
                if before is not None:
                    known[card.name] = (before.schema_hash, dict(before.card))
            await s.commit()                                     # done reading: nothing open while a model writes
            final, later = [], []
            enriched = 0
            for card in cards:
                prior = known.get(card.name)
                same = prior is not None and prior[0] == card.schema_hash() and not re_enrich
                if same and prior is not None:
                    card = _keep_enrichment(card, prior[1])       # unchanged tool: no model call, same words
                # new or changed tools; in the background also ones never described (a rate limit stopped it)
                if llm is not None and (not same or (enrich_mode == "background" and not card.enriched_description)):
                    if enrich_mode == "now":
                        card = await enrich(llm, card)
                        enriched += 1
                    elif enrich_mode == "background":
                        later.append(card.name)
                final.append(card)
            if final:
                await embedder.embed([final[0].name])            # a model loading on first use loads before any write
            keep_names = set()
            changed = 0
            for card in final:                                   # one short write for all of them
                _, did = await self.catalog.upsert(s, card, owner_id=user_id, embedder=embedder, server_id=row.id)
                keep_names.add(card.name)
                changed += did
            await s.execute(delete(m.ToolRow).where(m.ToolRow.server_id == row.id,
                                                    m.ToolRow.name.not_in(keep_names)))
            await self.catalog.bump(s)
            report = {"added": sorted(keep_names), "rejected": rejected, "changed": changed, "enriched": enriched,
                      "enrich_later": later, "risks": {c.name: c.risk.value for c in cards},
                      "no_output_shape": sorted(c.name for c in cards if not c.binding.expected_output)}
            await repo.set_status(server_id, "ready", report=report)
            return report
        except Exception as e:  # report any failure on the server row
            await s.rollback()
            status = "needs_sign_in" if status_of(e) == 401 else "error"     # a sign-in, not a fault
            await McpServerRepo(s, user_id).set_status(server_id, status, error=explain(e)[:500])
            await s.commit()
            log.warning("indexing MCP server %s failed: %s", server_id, explain(e))
            raise

    async def enrich_later(self, db: Database, user_id: str, server_id: str, names: list[str], *, llm: LLM | None,
                           embedder: Embedder) -> int:
        """Better descriptions for a server's tools, after they're already usable: one tool at a time, each read and
        saved in its own short session, the model's work in between with nothing open. A model that's rate-limiting
        stops it; the rest are picked up at the next refresh. A tool that changed or went meanwhile is left alone."""
        if llm is None:
            return 0
        done = 0
        for name in names:
            async with db.session() as s:
                row = await ToolRepo(s).find(user_id, name)
                if row is None or row.server_id != server_id:
                    continue
                card, shape = card_from_row(row), row.schema_hash
            try:
                better = await enrich(llm, card, stop_when_limited=True)
            except LLMError:
                log.info("the model is rate-limiting: %d of %s's tool descriptions left for later",
                         len(names) - done, server_id)
                break
            if better is card:
                continue
            async with db.session() as s:
                row = await ToolRepo(s).find(user_id, name)
                if row is None or row.schema_hash != shape:
                    continue                                     # refreshed meanwhile: that refresh decides
                await self.catalog.upsert(s, better, owner_id=user_id, embedder=embedder, server_id=server_id)
                await self.catalog.bump(s)
                await s.commit()
            done += 1
        return done

    async def register_tool(self, s: AsyncSession, user_id: str, contract: ToolContract, *, admin: bool, shared: bool,
                            llm: LLM | None, embedder: Embedder) -> dict[str, Any]:
        """Add one tool, or update it: registering it again puts it back through every rule."""
        problems = await self._problems(s, contract, None if shared else user_id)
        if problems:
            raise BadRequest("; ".join(problems))
        card = await enrich(llm, card_from_contract(contract, "system" if shared else user_id, admin=admin))
        _, changed = await self.catalog.upsert(s, card, owner_id=None if shared else user_id, embedder=embedder)
        await self.catalog.bump(s)
        return {"tool": card.name, "risk": card.risk.value, "changed": changed, "notes": _notes(contract, card)}

    async def review_tool(self, s: AsyncSession, user_id: str, contract: ToolContract, *, admin: bool,
                          shared: bool) -> dict[str, Any]:
        """What registering would do, without doing it."""
        owner_id = None if shared else user_id
        problems = await self._problems(s, contract, owner_id)
        card = card_from_contract(contract, "system" if shared else user_id, admin=admin)
        b = card.binding
        return {"ok": not problems, "problems": problems, "notes": _notes(contract, card), "tool": card.name,
                "risk": card.risk.value, "by_default": DEFAULT_BY_RISK[card.risk].value,
                "replaces": await ToolRepo(s).find(owner_id, card.name) is not None,
                "method": b.method, "url": b.endpoint, "sections": b.arg_sections, "retries": b.max_retries,
                "undo": b.saga.compensate_tool}

    async def _problems(self, s: AsyncSession, contract: ToolContract, owner_id: str | None) -> list[str]:
        problems = check_contract(contract)
        try:
            check_outbound_url(contract.endpoint.replace("{", "").replace("}", ""), allow_private=self.allow_private)
        except BadRequest as e:
            problems.append(f"endpoint: {e}")
        if contract.undo_tool and not await ToolRepo(s).find(owner_id, namespaced(contract.app, contract.undo_tool)):
            problems.append(f"undo_tool: register {contract.undo_tool} first")
        if owner_id is not None:                   # a user's own tool can't stand in for a built-in or shared app's
            try:
                await self.check_app_name(s, contract.app)
            except Conflict as e:
                problems.append(f"app: {e}")
        return problems

    async def remove_tool(self, s: AsyncSession, user_id: str, tool_id: str, *, admin: bool) -> None:
        """Remove a tool this person added (admins: a shared one). Built-in tools can't be removed."""
        row = await ToolRepo(s).get_visible(user_id, tool_id)
        if row.source == "native" or (row.owner_id is None and not admin):
            raise NotFound("tool not found")
        await s.delete(row)
        await self.catalog.bump(s)

    async def add_openapi(self, s: AsyncSession, user_id: str, *, app: str, spec: dict[str, Any], base_url: str,
                          auth_ref: str | None, llm: LLM | None, embedder: Embedder) -> list[str]:
        """Add every operation of an OpenAPI spec as tools, after checking the app name and the base address."""
        await self.check_app_name(s, app)
        check_outbound_url(base_url, allow_private=self.allow_private)
        cards = cards_from_openapi(app, user_id, spec, base_url, auth_ref)
        if not cards:
            raise BadRequest("no usable operations (each needs an operationId)")
        names = []
        for card in cards:
            card = await enrich(llm, card)
            await self.catalog.upsert(s, card, owner_id=user_id, embedder=embedder)
            names.append(card.name)
        await self.catalog.bump(s)
        return names

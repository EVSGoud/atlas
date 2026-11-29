"""MCP servers a person adds: by address, as a program on this computer, or from the official MCP Registry; signing in
to them; refreshing and removing them.

The rules live here, not in the routes (api/v1/tools.py only reads the request and calls these):
- a program runs with the person's rights on this computer, so only its owner adds one, in the desktop app, and only
  after seeing the exact command and saying yes;
- a registry entry's command is built here from the registry's entry, never taken from the caller;
- a sign-in address is single use and tied to the person (services/oauth.py), never a reusable link.
Reading a server's tools (indexing) is a background job: services/onboarding.py does it.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.errors import BadRequest, Forbidden
from atlas.core.security import Cipher
from atlas.domain.models import Principal
from atlas.infra.adapters.mcp_local import LocalServers
from atlas.infra.db.repositories import McpServerRepo
from atlas.infra.db.session import Database
from atlas.infra.queue.jobs import JobQueue
from atlas.integrations.mcp_registry import Registry, build_command
from atlas.integrations.mcp_registry import environment as registry_env
from atlas.integrations.mcp_registry import options as registry_options
from atlas.services.catalog import CatalogService
from atlas.services.connections import ConnectionService
from atlas.services.mcp_auth import SignInUnavailable, discover, host_of, provider_ref, same_site
from atlas.services.oauth import OAuthService
from atlas.services.onboarding import OnboardingService, server_of


class ServerService:
    def __init__(self, *, settings: Settings, db: Database, cipher: Cipher, queue: JobQueue,
                 onboarding: OnboardingService, catalog: CatalogService, oauth: OAuthService,
                 connections: ConnectionService, registry: Registry, local: LocalServers | None) -> None:
        self.settings, self.db, self.cipher, self.queue = settings, db, cipher, queue
        self.onboarding, self.catalog, self.oauth, self.connections = onboarding, catalog, oauth, connections
        self.registry, self.local = registry, local

    # ---------------------------------------------------------------- reading
    def view(self, r: Any) -> dict[str, Any]:
        """A server as the person sees it: a local one's environment shows its names, never the values."""
        out = {"id": r.id, "app": r.app, "url": r.url, "status": r.status, "error": r.error, "report": r.report,
               "kind": "local" if r.command else "remote", "signed_in_with": r.auth_ref}
        if r.command:
            env = server_of(r, self.cipher).env
            out |= {"command": r.command, "env": sorted(env),
                    "log": str(self.local.log_path(r.id)) if self.local else None,
                    "running": bool(self.local and r.id in self.local.running())}
        return out

    async def of(self, s: AsyncSession, user_id: str) -> list[dict[str, Any]]:
        """This person's servers as the app shows them."""
        return [self.view(r) for r in await McpServerRepo(s, user_id).list()]

    def why_no_programs(self, p: Principal) -> str | None:
        """Why this person can't add a program to run here, or None if they can."""
        if self.local is None:
            return "programs on this computer can only be added in the desktop app"
        if "admin" not in p.scopes:
            return "only the computer's owner can add a program for Atlas to run"
        return None

    # ---------------------------------------------------------------- adding
    async def add(self, p: Principal, *, app: str, url: str | None = None, command: list[str] | None = None,
                  env: dict[str, str] | None = None, auth_ref: str | None = None, approved: bool = False,
                  wait: bool = False) -> dict[str, Any]:
        """Save the server and queue reading its tools; with `wait`, return once they're read."""
        if command:
            why = self.why_no_programs(p)
            if why:
                raise Forbidden(why)
            if not approved:
                raise BadRequest(f"Atlas would run: {' '.join(command)}. Ask the person first, then send approved: true")
        async with self.db.session() as s:
            row = await self.onboarding.register_mcp_server(s, p.user_id, app=app, url=url, auth_ref=auth_ref,
                                                            command=command, env=env)
            server_id = row.id
        await self._index(p, server_id, wait=wait, job_id=f"mcp:{server_id}")
        async with self.db.session() as s:
            return self.view(await McpServerRepo(s, p.user_id).get(server_id))

    async def search_registry(self, p: Principal, q: str) -> list[dict[str, Any]]:
        """Servers in the official MCP Registry, with the ways each can be used here."""
        found = await self.registry.search(q)
        why = self.why_no_programs(p)
        for o in found:
            for opt in o["options"]:
                if opt["kind"] == "local" and why and "why_not" not in opt:
                    opt["why_not"] = why
        return found

    async def add_from_registry(self, p: Principal, *, name: str, option: str, app: str, inputs: dict[str, str],
                                env: dict[str, str], approved: bool, wait: bool = False) -> dict[str, Any]:
        """A program to run comes back first as the exact command, for the person to approve; asked again with
        `approved` it's added."""
        server = await self.registry.entry(name)
        kind, index = option.split(":")
        ways = server.get("remotes" if kind == "remote" else "packages") or []
        if int(index) >= len(ways):
            raise BadRequest("that option isn't in the registry's entry any more")
        chosen = next(o for o in registry_options(server) if o["id"] == option)
        if chosen.get("why_not"):
            raise BadRequest(f"Atlas can't use this: {chosen['why_not']}")
        if kind == "remote":
            return await self.add(p, app=app, url=ways[int(index)]["url"], wait=wait)
        command, needs = build_command(ways[int(index)], inputs)
        given, missing = registry_env(ways[int(index)], env)
        if needs or missing:
            raise BadRequest("still to fill in: " + ", ".join([n["label"] for n in needs] + missing))
        if not approved:
            return {"needs_approval": True, "command": command, "env": sorted(given), "app": app}
        return await self.add(p, app=app, command=command, env=given, approved=True, wait=wait)

    # ---------------------------------------------------------------- keeping up to date
    async def refresh(self, p: Principal, server_id: str, wait: bool = False) -> dict[str, str]:
        """Read a server's tools again; a program on this computer is restarted first, so an update takes effect."""
        async with self.db.session() as s:
            await McpServerRepo(s, p.user_id).get(server_id)          # theirs, or NotFound
        if self.local is not None:
            await self.local.stop(server_id)            # a local program is started fresh: an update takes effect
        await self._index(p, server_id, wait=wait)
        return {"id": server_id, "status": "indexing"}

    async def remove(self, s: AsyncSession, user_id: str, server_id: str) -> None:
        """Remove a server: stop its program, end its sign-in at the service, forget its sign-in setup, and drop its tools."""
        await McpServerRepo(s, user_id).delete(server_id)
        if self.local is not None:
            await self.local.stop(server_id)
        ref = provider_ref(server_id)                  # its sign-in goes with it: ended at the service, then forgotten
        await self.connections.forget(s, user_id, ref)
        await self.oauth.drop(s, ref)
        await self.catalog.bump(s)

    async def _index(self, p: Principal, server_id: str, *, wait: bool, job_id: str | None = None) -> None:
        job = {"type": "index_mcp", "key": f"mcp:{server_id}", "server_id": server_id, "principal": p.model_dump()}
        await self.queue.enqueue(job | ({"job_id": job_id} if job_id else {}), wait=wait)

    # ---------------------------------------------------------------- signing in
    async def sign_in(self, s: AsyncSession, p: Principal, server_id: str) -> dict[str, Any]:
        """Find the server's sign-in service and register Atlas with it (the first time), then give the address of its
        sign-in page and which site that is, to show the person before sending them there. Once signed in, the
        server's tools are read again (api/v1/vault.py)."""
        row = await McpServerRepo(s, p.user_id).get(server_id)
        if row.command:
            raise BadRequest("a program on this computer doesn't sign in: give it its keys as environment variables")
        ref = provider_ref(row.id)
        known = await self.oauth.provider(s, ref)
        if known is None or (not known.ready and not known.authorize_url):
            setup = await discover(row.url, redirect_uri=self.oauth.redirect_uri,
                                   allow_private=bool(self.settings.allow_private_endpoints))
            await self.oauth.save_discovered(s, ref, row.app, setup)
            known = await self.oauth.provider(s, ref)
        row.auth_ref = ref
        await s.commit()
        if known is None or not known.ready:
            raise SignInUnavailable(
                f"{row.app}'s sign-in doesn't let apps register themselves. Create an OAuth app on {row.app}'s site "
                f"with the callback address {self.oauth.redirect_uri}, then enter its client id here")
        url = await self.oauth.begin(s, p.user_id, ref)
        return {"id": row.id, "how": "oauth", "sign_in_url": url, "signs_in_at": host_of(known.authorize_url),
                "server_at": host_of(row.url), "same_site": same_site(known.authorize_url, row.url),
                "finish_here": self.settings.mode == "local"}     # the service sends the browser back to this computer

    async def set_sign_in_app(self, s: AsyncSession, user_id: str, server_id: str, client_id: str,
                              client_secret: str) -> dict[str, Any]:
        """For a server whose sign-in doesn't let apps register themselves (GitHub's): the OAuth app the person
        created there. Only for their own server's sign-in, whose addresses Atlas already found."""
        row = await McpServerRepo(s, user_id).get(server_id)
        if not await self.oauth.set_client(s, provider_ref(row.id), client_id, client_secret):
            raise BadRequest("press Sign in first, so Atlas can find this server's sign-in service")
        return {"id": row.id, "sign_in_ready": True}

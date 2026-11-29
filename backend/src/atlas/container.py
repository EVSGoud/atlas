"""Composition root: builds every service once from Settings. The API, the CLI, the
worker and the tests all start here, so wiring lives in exactly one place."""
from __future__ import annotations

import importlib
import json
from collections.abc import Callable
from typing import Any

import httpx

from atlas.core.changes import Changes
from atlas.core.config import Settings
from atlas.core.security import Cipher
from atlas.infra.adapters.mcp_local import LocalServers
from atlas.infra.adapters.native import NativeRegistry
from atlas.infra.db.repositories import seal_existing
from atlas.infra.db.session import Database
from atlas.infra.email import Email, Mailer, make_mailer
from atlas.infra.embeddings.providers import HashingEmbedder
from atlas.infra.queue.jobs import ArqQueue, InProcessQueue, JobQueue
from atlas.integrations.mcp_registry import Registry
from atlas.services.auth import AuthService
from atlas.services.catalog import CatalogService
from atlas.services.chats import ChatService
from atlas.services.connections import ConnectionService
from atlas.services.desktop import DesktopService
from atlas.services.executor import Budget, Executor
from atlas.services.models import ModelService
from atlas.services.oauth import OAuthService
from atlas.services.onboarding import OnboardingService
from atlas.services.planner import Planner
from atlas.services.policies import PolicyService
from atlas.services.preferences import PreferenceService
from atlas.services.search.tool_index import ToolIndex
from atlas.services.servers import ServerService
from atlas.services.setup import SetupService


class Container:
    def __init__(self, settings: Settings, *, plugins: list[str] | None = None,
                 http_factory: Callable[[], httpx.AsyncClient] | None = None,
                 retry_delay: float = 0.5, mailer: Mailer | None = None) -> None:
        self.settings = settings
        self.mailer = mailer or make_mailer(settings)
        self.cipher = Cipher(settings.encryption_key)
        self.db = Database(settings.database_url, self.cipher)
        self.natives = NativeRegistry()
        self.index = ToolIndex(is_postgres=self.db.is_postgres)
        self.catalog = CatalogService(self.index)
        self.models = ModelService(settings, self.cipher, http_factory)
        self.policies = PolicyService()
        self.chats = ChatService()
        self.setup = SetupService()
        self.preferences = PreferenceService(settings)
        self.oauth = OAuthService(settings, self.cipher)
        self.connections = ConnectionService(self.cipher, settings=settings, oauth=self.oauth,
                                             nango_url=settings.nango_url, nango_secret=settings.nango_secret_key)
        self.http_client: httpx.AsyncClient | None = None     # shared by HTTP tools; None = adapter default
        self.outbound = httpx.AsyncClient(timeout=20)          # model onboarding (provider model lists, OpenRouter)
        # MCP servers that are programs on this computer: the desktop app only, never a server others reach
        self.local_mcp = LocalServers(settings.data_dir / "logs" / "mcp") if settings.mode == "local" else None
        self.registry = Registry(settings.mcp_registry_url)
        self.onboarding = OnboardingService(self.catalog, allow_private=bool(settings.allow_private_endpoints),
                                            cipher=self.cipher, local=self.local_mcp)
        self.auth = AuthService(settings)
        self.desktop = DesktopService(settings, self.auth) if settings.single_user else None
        self.planner = Planner(menu_size=settings.tool_budget)
        self.changes = Changes()                     # wakes the live update streams (api/v1/chat.py)
        self.executor = Executor(budget=Budget(max_tool_calls=settings.max_tool_calls_per_run,
                                               max_llm_calls=settings.max_llm_calls_per_run,
                                               max_tokens=settings.max_tokens_per_run,
                                               max_seconds=settings.run_timeout_s), retry_delay=retry_delay,
                                 connect_mode=settings.connect_mode, confirm_outbound=settings.confirm_outbound,
                                 # an answer can reach a waiting call only in this process: with workers, pause
                                 elicit_wait_s=0 if settings.queue == "arq" else settings.elicit_wait_s)
        from atlas.services.assistant import AssistantService
        self.assistant = AssistantService(self)
        self.queue: JobQueue = (ArqQueue(settings.redis_url) if settings.queue == "arq"
                                else InProcessQueue(self.handle_job))
        self.servers = ServerService(settings=settings, db=self.db, cipher=self.cipher, queue=self.queue,
                                     onboarding=self.onboarding, catalog=self.catalog, oauth=self.oauth,
                                     connections=self.connections, registry=self.registry, local=self.local_mcp)
        self.auth.outbox = self._queue_email
        self.pinned: list[str] = []
        self.library: Any = None                     # atlas.plugins.library sets its LibraryManager here
        self._startup: list[Callable[[], None]] = []
        self._shutdown: list[Callable[[], None]] = []
        for spec in plugins or []:
            self.load_plugin(spec)

    def load_plugin(self, spec: str) -> Any:
        """`package.module` or `package.module:function`; the function receives the container
        and registers native tools (`container.natives.tool(...)`), pinned tools, etc."""
        mod_name, _, fn_name = spec.partition(":")
        fn = getattr(importlib.import_module(mod_name), fn_name or "register")
        return fn(self)

    def on_startup(self, fn: Callable[[], None]) -> None:
        """Plugins start background work here (after the database is ready), and stop it in on_shutdown."""
        self._startup.append(fn)

    def on_shutdown(self, fn: Callable[[], None]) -> None:
        """Register something a plugin needs to stop when Atlas shuts down."""
        self._shutdown.append(fn)

    async def handle_job(self, job: dict[str, Any]) -> None:
        """Every background job lands here, in the worker (cloud) or the API process (local)."""
        if job["type"] == "email":
            await self.mailer.send(Email(**json.loads(self.cipher.decrypt(job["email"]))))
        else:
            await self.assistant.handle_job(job)

    async def _queue_email(self, msg: Email) -> None:
        # encrypted: reset and verification links must not sit readable in Redis or in job logs
        body = json.dumps({"to": msg.to, "subject": msg.subject, "text": msg.text, "html": msg.html})
        await self.queue.enqueue({"type": "email", "key": "email", "email": self.cipher.encrypt(body)})

    async def startup(self) -> None:
        """Sync native tools into the catalog (system tools are embedded with the offline
        embedder now; other embedding spaces are filled lazily on first use)."""
        async with self.db.session() as s:
            await seal_existing(s)
            await self.catalog.sync_natives(s, self.natives, HashingEmbedder())
            if self.desktop:
                await self.desktop.owner(s)
        for fn in self._startup:
            fn()

    async def shutdown(self) -> None:
        """Stop plugins, wait for background jobs, stop local MCP programs, and close the database."""
        for fn in reversed(self._shutdown):
            fn()
        if isinstance(self.queue, InProcessQueue):
            await self.queue.drain()
        if self.local_mcp is not None:
            await self.local_mcp.close()                 # the programs Atlas started stop with it
        await self.db.dispose()

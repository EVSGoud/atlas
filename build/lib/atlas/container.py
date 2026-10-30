"""Composition root: builds every service once from Settings. The API, the CLI, the
worker and the tests all start here, so wiring lives in exactly one place."""
from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

import httpx

from atlas.core.config import Settings
from atlas.core.security import Cipher
from atlas.infra.adapters.native import NativeRegistry
from atlas.infra.db.session import Database
from atlas.infra.embeddings.providers import HashingEmbedder
from atlas.infra.queue.jobs import ArqQueue, InProcessQueue, JobQueue
from atlas.services.auth import AuthService
from atlas.services.catalog import CatalogService
from atlas.services.connections import ConnectionService
from atlas.services.executor import Budget, Executor
from atlas.services.models import ModelService
from atlas.services.onboarding import OnboardingService
from atlas.services.planner import Planner
from atlas.services.policies import PolicyService
from atlas.services.search.tool_index import ToolIndex


class Container:
    def __init__(self, settings: Settings, *, plugins: list[str] | None = None,
                 http_factory: Callable[[], httpx.AsyncClient] | None = None,
                 retry_delay: float = 0.5) -> None:
        self.settings = settings
        self.db = Database(settings.database_url)
        self.cipher = Cipher(settings.encryption_key)
        self.natives = NativeRegistry()
        self.index = ToolIndex(is_postgres=self.db.is_postgres)
        self.catalog = CatalogService(self.index)
        self.models = ModelService(settings, self.cipher, http_factory)
        self.policies = PolicyService()
        self.connections = ConnectionService(self.cipher, nango_url=settings.nango_url,
                                             nango_secret=settings.nango_secret_key)
        self.onboarding = OnboardingService(self.catalog, allow_private=bool(settings.allow_private_endpoints))
        self.auth = AuthService(settings)
        self.planner = Planner()
        self.executor = Executor(budget=Budget(max_tool_calls=settings.max_tool_calls_per_run,
                                               max_llm_calls=settings.max_llm_calls_per_run,
                                               max_seconds=settings.run_timeout_s), retry_delay=retry_delay)
        from atlas.services.assistant import AssistantService
        self.assistant = AssistantService(self)
        self.queue: JobQueue = (ArqQueue(settings.redis_url) if settings.queue == "arq"
                                else InProcessQueue(self.assistant.handle_job))
        self.pinned: list[str] = []
        for spec in plugins or []:
            self.load_plugin(spec)

    def load_plugin(self, spec: str) -> Any:
        """`package.module` or `package.module:function`; the function receives the container
        and registers native tools (`container.natives.tool(...)`), pinned tools, etc."""
        mod_name, _, fn_name = spec.partition(":")
        fn = getattr(importlib.import_module(mod_name), fn_name or "register")
        return fn(self)

    async def startup(self) -> None:
        """Sync native tools into the catalog (system tools are embedded with the offline
        embedder now; other embedding spaces are filled lazily on first use)."""
        async with self.db.session() as s:
            await self.catalog.sync_natives(s, self.natives, HashingEmbedder())

    async def shutdown(self) -> None:
        if isinstance(self.queue, InProcessQueue):
            await self.queue.drain()
        await self.db.dispose()

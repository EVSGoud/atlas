"""The library facade used by the CLI, the Atlas tool plugin and the demo server."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from atlas.library.config import LibraryConfig
from atlas.library.indexer import Indexer, ScanReport
from atlas.library.models import ModelHub
from atlas.library.search import Searcher
from atlas.library.store import LibraryStore
from atlas.library.watch import Watcher


class Library:
    def __init__(self, cfg: LibraryConfig, *, rebuild: bool = False) -> None:
        self.cfg = cfg
        if rebuild:
            for suffix in ("", "-wal", "-shm"):
                cfg.db_path.with_name(cfg.db_path.name + suffix).unlink(missing_ok=True)
        self.hub = ModelHub(cfg)
        dims = None if LibraryStore.exists(cfg.db_path) else {"text": self.hub.text_dim, "image": self.hub.image_dim}
        self.store = LibraryStore(cfg.db_path, cfg.model_ids, dims)
        self.indexer = Indexer(cfg, self.store, self.hub)
        self.searcher = Searcher(self.store, self.hub)
        self.watcher: Watcher | None = None

    @classmethod
    def from_settings(cls, settings: Any, **kw: Any) -> Library:
        """The library as Atlas's settings describe it."""
        return cls(LibraryConfig(db_path=settings.data_dir / "library.db", roots=list(settings.library_roots)), **kw)

    def index(self, progress: Callable[[str], None] | None = None) -> ScanReport:
        """Scan and index the folders; the report."""
        return self.indexer.scan(progress)

    def search(self, query: str, k: int = 10, **kw: Any) -> dict[str, Any]:
        """Search the library."""
        return self.searcher.search(query, k, **kw)

    def watch(self, *, initial_scan: bool = True, on_change: Callable[[ScanReport], None] | None = None,
              rescan_s: float = 3600.0) -> Watcher:
        """Watch the folders and index files after they stop changing, with a periodic rescan."""
        self.watcher = Watcher(self.indexer, debounce_s=self.cfg.debounce_s, rescan_s=rescan_s, on_change=on_change)
        self.watcher.start(initial_scan)
        return self.watcher

    def stats(self) -> dict[str, Any]:
        """How much is indexed, which folders, and which device the models run on."""
        return {**self.store.stats(), "roots": [str(r) for r in self.cfg.roots], "device": self.hub.device}

    def close(self) -> None:
        """Stop watching and close the database."""
        if self.watcher:
            self.watcher.stop()
        self.store.close()

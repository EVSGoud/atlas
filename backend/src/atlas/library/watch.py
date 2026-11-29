"""Keep the index current: watch the roots and re-index files after they stop changing.

The OS watcher (watchdog: ReadDirectoryChangesW on Windows, FSEvents, inotify) can drop
events when many files change at once, so the service also runs a full catch-up scan at
startup and every `rescan_s` seconds. Index work runs on one background thread.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from atlas.library.indexer import Indexer, ScanReport

log = logging.getLogger("atlas.library")


class Watcher:
    def __init__(self, indexer: Indexer, *, debounce_s: float = 2.0, rescan_s: float = 3600.0,
                 on_change: Callable[[ScanReport], None] | None = None) -> None:
        self.indexer, self.debounce_s, self.rescan_s, self.on_change = indexer, debounce_s, rescan_s, on_change
        self._pending: dict[str, float] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._observer: Any = None
        self._thread: threading.Thread | None = None

    def start(self, initial_scan: bool = True) -> None:
        """Start watching the folders (after an initial scan, by default)."""
        from watchdog.events import FileSystemEvent, FileSystemEventHandler
        from watchdog.observers import Observer

        watcher = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event: FileSystemEvent) -> None:
                if event.is_directory:
                    return
                for p in (event.src_path, getattr(event, "dest_path", "")):
                    if p:
                        watcher.touch(Path(str(p)))

        self._observer = Observer()
        for root in self.indexer.cfg.roots:
            self._observer.schedule(Handler(), str(root), recursive=True)
        self._observer.start()
        self._thread = threading.Thread(target=self._run, args=(initial_scan,), name="library-watcher", daemon=True)
        self._thread.start()

    def touch(self, path: Path) -> None:
        """Note that a file changed; it's indexed once it stops changing."""
        with self._lock:
            self._pending[str(path)] = time.monotonic()

    def stop(self) -> None:
        """Stop watching."""
        self._stop.set()
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
        if self._thread is not None:
            self._thread.join(timeout=30)

    def _run(self, initial_scan: bool) -> None:
        last_scan = time.monotonic() if not initial_scan else 0.0
        while not self._stop.is_set():
            try:
                if time.monotonic() - last_scan >= self.rescan_s or last_scan == 0.0:
                    self._report(self.indexer.scan())
                    last_scan = time.monotonic()
                now = time.monotonic()
                with self._lock:
                    ready = [p for p, t in self._pending.items() if now - t >= self.debounce_s]
                    for p in ready:
                        del self._pending[p]
                # new paths first, so a rename's destination finds the vanished source by hash
                for p in sorted(ready, key=lambda s: not Path(s).exists()):
                    self._report(self.indexer.index_path(Path(p)))
            except Exception:  # keep watching; the next scan retries whatever failed
                log.exception("library watcher iteration failed")
            self._stop.wait(0.5)

    def _report(self, r: ScanReport) -> None:
        if (r.added or r.updated or r.renamed or r.removed or r.failed) and self.on_change:
            self.on_change(r)

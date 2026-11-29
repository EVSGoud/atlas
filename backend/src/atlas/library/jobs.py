"""Background indexing: one thread does all library writes, in batches, and can be paused, resumed or
cancelled at any file boundary.

    plan     list what the folders' rules include and which of those need work (cheap: size + mtime)
    index    work through them in batches, quick kinds first. Every file commits on its own, so stopping,
             a crash or quitting the app loses at most the file in progress; the next scan carries on.
    prune    after a complete pass, drop records of files that are gone or no longer included

Between files it honours pause and cancel, waits while on battery (when asked to), and in gentle mode
rests as long as the last file took, so the computer stays responsive. Changed files reported by the
watcher are indexed one by one while no scan runs.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from atlas.library.indexer import Planned, ScanReport

log = logging.getLogger("atlas.library")


class Engine(Protocol):
    """What the runner needs from the library (the Indexer has all of it)."""

    def plan(self) -> list[Planned]:
        """The files a scan should look at, in order."""
    def is_current(self, f: Planned) -> bool:
        """Whether a planned file is already indexed as it is now."""
    def index_file(self, p: Path, report: ScanReport, progress: Callable[[str], None] | None = None) -> None:
        """Index one file into the report."""
    def index_path(self, path: Path, progress: Callable[[str], None] | None = None) -> ScanReport:
        """Index one path (a file that changed); the report."""
    def prune(self, seen: set[str]) -> list[str]:
        """Remove indexed files that weren't seen in the scan; their paths."""
    def remove_under(self, root: Path) -> int:
        """Remove everything indexed under a folder; how many files."""


@dataclass
class Progress:
    state: str = "idle"            # idle | loading | planning | indexing | paused | waiting_for_power | error
    total: int = 0                 # files that need work in this scan
    done: int = 0
    unchanged: int = 0
    added: int = 0
    updated: int = 0
    failed: int = 0
    removed: int = 0
    batch: int = 0
    batches: int = 0
    current: str = ""
    started_at: float | None = None
    finished_at: float | None = None
    eta_s: float | None = None
    error: str = ""
    recent_failures: list[dict[str, str]] = field(default_factory=list)


class Cancelled(Exception):
    pass


class IndexRunner:
    def __init__(self, open_engine: Callable[[], Engine], *, prefs: Any, on_battery: Callable[[], bool],
                 on_state: Callable[[dict[str, Any]], None] | None = None, debounce_s: float = 2.0) -> None:
        self.open_engine, self.prefs, self.on_battery = open_engine, prefs, on_battery
        self.on_state = on_state or (lambda _: None)      # persists scan_pending / paused across restarts
        self.debounce_s = debounce_s
        self.progress = Progress()
        self._engine: Engine | None = None
        self._commands: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._touched: dict[str, float] = {}
        self._lock = threading.Lock()
        self._run = threading.Event()        # set = not paused
        self._run.set()
        self._cancel = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_full = 0.0

    # ------------------------------------------------------------ control (any thread)
    def start(self) -> None:
        """Start the indexing thread."""
        self._thread = threading.Thread(target=self._loop, name="library-indexer", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Stop the indexing thread, waiting up to `timeout` seconds."""
        self._stop.set()
        self._run.set()
        if self._thread:
            self._thread.join(timeout)

    def scan(self) -> None:
        """Ask for a scan."""
        self._cancel.clear()
        self._commands.put(("scan", None))
        self.on_state({"scan_pending": True})

    def remove(self, root: Path) -> None:
        """Ask for everything under a folder to be removed from the index."""
        self._commands.put(("remove", root))

    def pause(self) -> None:
        """Pause at the next file boundary."""
        self._run.clear()
        self.on_state({"paused": True})

    def resume(self) -> None:
        """Carry on after a pause."""
        self._run.set()
        self.on_state({"paused": False})

    def cancel(self) -> None:
        """Stop the current scan at the next file boundary."""
        self._cancel.set()
        self._run.set()
        self.on_state({"scan_pending": False, "paused": False})

    def touch(self, path: Path) -> None:
        """Note that a file changed, to index it once it stops changing."""
        with self._lock:
            self._touched[str(path)] = time.monotonic()

    def reload(self) -> None:
        """Folders or preferences changed: nothing to do, this thread shares the manager's objects."""

    @property
    def running(self) -> bool:
        """Whether the indexing thread has started."""
        return self._thread is not None

    @property
    def paused(self) -> bool:
        """Whether indexing is paused."""
        return not self._run.is_set()

    def snapshot(self) -> dict[str, Any]:
        """The job's progress for the app: state, counts, batch and ETA."""
        out = asdict(self.progress)
        if self.paused and out["state"] in ("indexing", "idle", "planning"):
            out["state"] = "paused"
        return out

    # ------------------------------------------------------------ the thread
    def engine(self) -> Engine:
        """The indexing engine, opened (and its models loaded) on first use."""
        if self._engine is None:
            self.progress.state = "loading"
            self._engine = self.open_engine()
        return self._engine

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                cmd, arg = self._commands.get(timeout=0.5)
            except queue.Empty:
                cmd, arg = "", None
            try:
                if cmd == "scan":
                    self._scan()
                elif cmd == "remove":
                    n = self.engine().remove_under(arg)
                    log.info("forgot %d files under %s", n, arg)
                elif self._run.is_set():
                    self._changed_files()
                    if self.prefs.rescan_hours and self._last_full and \
                            time.time() - self._last_full > self.prefs.rescan_hours * 3600:
                        self.scan()
            except Cancelled:
                self.progress.state = "idle"
            except Exception as e:  # the next scan retries; show what went wrong meanwhile
                log.exception("library job failed")
                self.progress.state, self.progress.error = "error", f"{type(e).__name__}: {e}"
            if self.progress.state not in ("idle", "error"):
                self.progress.state = "idle"

    def _scan(self) -> None:
        engine = self.engine()
        p = self.progress = Progress(state="planning", started_at=time.time())
        planned = engine.plan()
        todo = [f for f in planned if not engine.is_current(f)]
        p.unchanged, p.total = len(planned) - len(todo), len(todo)
        size = max(1, int(self.prefs.batch_size))
        p.batches = (len(todo) + size - 1) // size
        p.state = "indexing"
        durations: list[float] = []
        for start in range(0, len(todo), size):
            p.batch = start // size + 1
            for f in todo[start:start + size]:
                self._checkpoint()
                p.current = str(f.path)
                report, t0 = ScanReport(), time.monotonic()
                engine.index_file(f.path, report)
                took = time.monotonic() - t0
                durations = (durations + [took])[-50:]
                p.done += 1
                p.added, p.updated = p.added + len(report.added), p.updated + len(report.updated)
                p.unchanged += report.unchanged + len(report.renamed)
                if report.failed:
                    p.failed += 1
                    p.recent_failures = (p.recent_failures + [{"path": report.failed[0][0], "error": report.failed[0][1]}])[-20:]
                p.eta_s = round(sum(durations) / len(durations) * (p.total - p.done) *
                                (2 if self.prefs.mode == "gentle" else 1), 1)
                if self.prefs.mode == "gentle":
                    self._rest(min(took, 5.0))
        p.removed = len(engine.prune({str(f.path) for f in planned}))
        p.current, p.finished_at, p.eta_s, p.state = "", time.time(), 0, "idle"
        self._last_full = time.time()
        self.on_state({"scan_pending": False, "last_scan_at": p.finished_at})

    def _changed_files(self) -> None:
        now = time.monotonic()
        with self._lock:
            ready = [p for p, t in self._touched.items() if now - t >= self.debounce_s]
            for path in ready:
                del self._touched[path]
        # new paths first, so a rename's destination finds the vanished source by its hash
        for path in sorted(ready, key=lambda s: not Path(s).exists()):
            self.engine().index_path(Path(path))

    def _checkpoint(self) -> None:
        """Between files: stop if cancelled; wait while paused or (if asked) on battery."""
        while True:
            if self._cancel.is_set() or self._stop.is_set():
                self._cancel.clear()
                raise Cancelled
            if not self._run.is_set():
                self.progress.state = "paused"
                self._run.wait(1.0)
                continue
            if self.prefs.only_on_power and self.on_battery():
                self.progress.state = "waiting_for_power"
                self._stop.wait(10.0)
                continue
            self.progress.state = "indexing"
            return

    def _rest(self, seconds: float) -> None:
        self._stop.wait(seconds)

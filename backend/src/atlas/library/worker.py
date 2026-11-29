"""Indexing in its own process, so the models it runs (torch, OCR, Whisper, Florence-2) can't stall or crash
the app, and the OS schedules it below everything the user is doing.

    the app    IndexProcess: the same controls as IndexRunner (scan, pause, touch, ...), sent as messages;
               owns library.json, shows the child's latest progress, restarts the child if it dies
    the child  run_child: an IndexRunner over the real Library, at below-normal priority; reads the
               folders and preferences from library.json and reports progress and state back

Both open library.db (SQLite in WAL mode): the child writes, the app's search reads.
"""
from __future__ import annotations

import importlib
import logging
import multiprocessing as mp
import os
import queue
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from atlas.library.jobs import Progress

log = logging.getLogger("atlas.library")
RESTARTS = (2.0, 10.0, 60.0)          # seconds before each restart after a crash; then it stays down


class IndexProcess:
    def __init__(self, data_dir: Path, *, on_state: Callable[[dict[str, Any]], None],
                 engine: str = "atlas.library.worker:open_library") -> None:
        self.data_dir, self.on_state, self.engine = data_dir, on_state, engine
        self._ctx = mp.get_context("spawn")             # never fork a process that may hold CUDA or threads
        self._proc: Any = None
        self._commands: Any = None
        self._events: Any = None
        self._progress: dict[str, Any] = {**asdict(Progress()), "device": None}   # until the child reports
        self._paused = False
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self.crashes: list[float] = []
        self._gave_up = False

    # ------------------------------------------------------------ controls (the same as IndexRunner's)
    def start(self) -> None:
        """Start the indexing process, and the thread that restarts it if it dies."""
        self._spawn()
        self._thread = threading.Thread(target=self._supervise, name="library-supervisor", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Stop the indexing process, waiting up to `timeout` seconds."""
        self._stopping.set()
        self._send("stop")
        if self._proc is not None:
            self._proc.join(timeout)
            if self._proc.is_alive():
                self._proc.terminate()
        if self._thread:
            self._thread.join(timeout)

    def scan(self) -> None:
        """Ask the process for a scan."""
        self.on_state({"scan_pending": True})
        self._send("scan")

    def remove(self, root: Path) -> None:
        """Ask the process to remove everything under a folder."""
        self._send("remove", str(root))

    def pause(self) -> None:
        """Pause indexing."""
        self._paused = True
        self.on_state({"paused": True})
        self._send("pause")

    def resume(self) -> None:
        """Carry on indexing."""
        self._paused = False
        self.on_state({"paused": False})
        self._send("resume")

    def cancel(self) -> None:
        """Stop the current scan."""
        self._paused = False
        self.on_state({"scan_pending": False, "paused": False})
        self._send("cancel")

    def touch(self, path: Path) -> None:
        """Tell the process a file changed."""
        self._send("touch", str(path))

    def reload(self) -> None:
        """library.json changed (folders or preferences)."""
        self._send("reload")

    @property
    def running(self) -> bool:
        """Whether the process has been started."""
        return self._thread is not None

    @property
    def paused(self) -> bool:
        """Whether indexing is paused."""
        return self._paused

    def snapshot(self) -> dict[str, Any]:
        """The job's progress as the process last reported it, showing a pause or resume at once."""
        out = dict(self._progress)
        if self._paused and out.get("state") in ("indexing", "idle", "planning"):
            out["state"] = "paused"            # at once, before the child's next report
        elif not self._paused and out.get("state") == "paused":
            out["state"] = "indexing" if out.get("done", 0) < out.get("total", 0) else "idle"
        return out

    # ------------------------------------------------------------ the child's lifecycle
    def _send(self, cmd: str, arg: Any = None) -> None:
        if self._commands is not None:
            self._commands.put((cmd, arg))

    def _spawn(self) -> None:
        self._commands, self._events = self._ctx.Queue(), self._ctx.Queue()
        self._proc = self._ctx.Process(target=run_child, args=(str(self.data_dir), self.engine, self._commands,
                                                               self._events), name="atlas-indexer", daemon=True)
        self._proc.start()
        if self._paused:
            self._send("pause")

    def _supervise(self) -> None:
        while not self._stopping.is_set():
            try:
                kind, data = self._events.get(timeout=0.5)
            except queue.Empty:
                kind, data = "", None
            except (EOFError, OSError):
                kind, data = "", None
            if kind == "progress":
                self._progress = data
            elif kind == "state":
                self.on_state(data)
            if self._proc.is_alive() or self._stopping.is_set() or self._gave_up:
                continue
            self._restart(self._proc.exitcode)

    def _restart(self, code: int | None) -> None:
        now = time.time()
        self.crashes = [t for t in self.crashes if now - t < 600] + [now]
        n = len(self.crashes)
        log.error("the indexer stopped unexpectedly (exit code %s)", code)
        if n > len(RESTARTS):
            self._progress = {**self._progress, "state": "error", "error":
                              f"the indexer keeps stopping (exit code {code}); see the log, then restart Atlas"}
            self._gave_up = True
            return
        self._progress = {**self._progress, "state": "error",
                          "error": f"the indexer stopped (exit code {code}); restarting it"}
        if self._stopping.wait(RESTARTS[n - 1]):
            return
        self._spawn()
        self._send("scan")             # unfinished work resumes; finished files are skipped as current


# ---------------------------------------------------------------- the child process
def open_library(data_dir: Path) -> tuple[Callable[[], Any], Any, Callable[[], str | None]]:
    """(open the engine, the folder store, the device once loaded) for the real library."""
    from atlas.library.folders import FolderStore
    store = FolderStore(data_dir / "library.json")
    lib: list[Any] = []

    def engine() -> Any:
        if not lib:
            from atlas.library import Library, LibraryConfig
            lib.append(Library(LibraryConfig(db_path=data_dir / "library.db", folders=store.folders,
                                             captions=store.prefs.captions)))
        return lib[0].indexer

    return engine, store, lambda: lib[0].hub.device if lib else None


def _below_normal() -> None:
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
        else:
            os.nice(10)
    except (OSError, AttributeError):
        pass


def run_child(data_dir: str, engine: str, commands: Any, events: Any) -> None:
    """The indexing process itself: runs the indexing thread and answers commands from the app, pausing on battery when
    asked to."""
    from atlas.infra.system import on_battery
    from atlas.library.folders import FolderStore
    from atlas.library.jobs import IndexRunner

    logging.basicConfig(level=logging.INFO, format="%(asctime)s indexer %(levelname)s %(message)s")
    _below_normal()
    module, _, name = engine.partition(":")
    open_engine, store, device = getattr(importlib.import_module(module), name)(Path(data_dir))
    runner = IndexRunner(open_engine, prefs=store.prefs, on_battery=on_battery,
                         on_state=lambda st: events.put(("state", st)))
    runner.start()
    last: dict[str, Any] = {}
    while True:
        try:
            cmd, arg = commands.get(timeout=0.5)
        except queue.Empty:
            cmd, arg = "", None
        if cmd == "stop":
            runner.stop()
            return
        if cmd == "scan":
            runner.scan()
        elif cmd == "remove":
            runner.remove(Path(arg))
        elif cmd in ("pause", "resume", "cancel"):
            getattr(runner, cmd)()
        elif cmd == "touch":
            runner.touch(Path(arg))
        elif cmd == "reload":
            fresh = FolderStore(Path(data_dir) / "library.json")
            store.folders[:] = fresh.folders                    # the open Library shares this list
            for key, value in vars(fresh.prefs).items():
                setattr(store.prefs, key, value)
        snap = {**runner.snapshot(), "device": device()}
        if snap != last:
            events.put(("progress", snap))
            last = snap

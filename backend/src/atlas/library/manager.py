"""The library as the desktop app runs it: folders and preferences (library.json), background indexing
(in its own process, see worker.py; or a thread with ATLAS_LIBRARY_PROCESS=false), a file watcher, and
the search tool's shared Library. The API and the Atlas tools both go through here. Opening the Library
(torch, the models) waits until there is something to index or search.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from atlas.infra.system import on_battery
from atlas.library.folders import KINDS, Folder, FolderStore, Preferences, blocked, check_folder, download_mb, estimate, kind_of
from atlas.library.jobs import IndexRunner
from atlas.library.worker import IndexProcess

log = logging.getLogger("atlas.library")
NEEDS = ("torch", "sentence_transformers", "transformers", "sqlite_vec", "watchdog", "PIL")
SUGGESTED = ("Documents", "Pictures", "Downloads", "Desktop", "Music", "Videos")


class LibraryUnavailable(RuntimeError):
    pass


class LibraryManager:
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.db_path: Path = settings.data_dir / "library.db"
        self.store = FolderStore(settings.data_dir / "library.json", seed_roots=list(settings.library_roots))
        missing = [m for m in NEEDS if importlib.util.find_spec(m) is None]
        self.unavailable = (f"the library needs extra packages ({', '.join(missing)}): "
                            'pip install "atlas-assistant[library]"') if missing else ""
        self._lib: Any = None
        self._open_lock = threading.Lock()
        self._observer: Any = None
        self.runner: IndexRunner | IndexProcess = (
            IndexProcess(settings.data_dir, on_state=self._remember) if settings.library_process else
            IndexRunner(lambda: self.get().indexer, prefs=self.store.prefs, on_battery=on_battery,
                        on_state=self._remember))

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """Start background indexing and watching for changes, as the preferences say."""
        if self.unavailable:
            return
        self.runner.start()
        if self.store.state.get("paused"):
            self.runner.pause()
        if self.store.folders and (self.store.state.get("scan_pending") or not self.store.state.get("last_scan_at")):
            self.runner.scan()                     # carry on where the last run stopped
        self._watch()

    def stop(self) -> None:
        """Stop watching and indexing."""
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
        self.runner.stop()
        if self._lib is not None:
            self._lib.close()

    def get(self) -> Any:
        """The shared Library (for search and for the runner), opened on first use."""
        if self.unavailable:
            raise LibraryUnavailable(self.unavailable)
        with self._open_lock:
            if self._lib is None:
                from atlas.library import Library, LibraryConfig
                self._lib = Library(LibraryConfig(db_path=self.db_path, folders=self.store.folders,
                                                  captions=self.store.prefs.captions))
            return self._lib

    # ------------------------------------------------------------ what the UI shows
    def overview(self) -> dict[str, Any]:
        """Everything the Library screen shows: folders with their counts, preferences, the job's progress."""
        counts, job = self._indexed_counts(), self.runner.snapshot()
        return {"available": not self.unavailable, "reason": self.unavailable,
                "folders": [{**asdict(f), "indexed": counts.get(f.id)} for f in self.store.folders],
                "preferences": asdict(self.store.prefs), "job": job,
                "last_scan_at": self.store.state.get("last_scan_at"), "kinds": list(KINDS),
                "device": job.get("device") or (self._lib.hub.device if self._lib is not None else None)}

    def failures(self) -> list[dict[str, Any]]:
        """Files that couldn't be indexed, and why."""
        if self._lib is None:
            return []
        return [{"path": f.path, "error": f.error, "at": f.indexed_at}
                for f in self._lib.store.files() if f.status == "failed"]

    def suggestions(self) -> list[dict[str, Any]]:
        """Usual folders on this computer worth indexing (Documents, Pictures…), and whether each is added."""
        home = Path.home()
        taken = [f.root for f in self.store.folders]
        return [{"path": str(home / name), "name": name, "added": (home / name).resolve() in taken}
                for name in SUGGESTED if (home / name).is_dir()]

    def browse(self, raw: str | None) -> dict[str, Any]:
        """Sub-folders of a folder, for picking one in the browser (no files are listed)."""
        p = Path(raw).expanduser().resolve() if raw else Path.home()
        if not p.is_dir():
            raise ValueError(f"{p} is not a folder")
        try:
            dirs = sorted((e.name for e in os.scandir(p) if e.is_dir(follow_symlinks=False) and not blocked(e.name)),
                          key=str.lower)
        except PermissionError as e:
            raise ValueError(f"can't open {p}") from e
        return {"path": str(p), "parent": str(p.parent) if p.parent != p else None, "dirs": dirs[:500]}

    def estimate(self, path: str, kinds: list[str] | None = None, exclude: list[str] | None = None,
                 max_files: int | None = None) -> dict[str, Any]:
        """How many files of each kind a folder has, and roughly how long indexing it would take."""
        root = check_folder(path, self.store.folders, self.settings.data_dir)
        f = Folder(path=str(root), kinds=_kinds(kinds), exclude=exclude or [], max_files=max_files)
        from atlas.library.config import LibraryConfig
        ids = LibraryConfig(db_path=self.db_path, captions=self.store.prefs.captions).model_ids
        return {"path": str(root), **estimate(f, self._max_mb()), "download_mb": download_mb(f.kinds, ids)}

    # ------------------------------------------------------------ changes
    def add_folder(self, path: str, *, kinds: list[str] | None = None, exclude: list[str] | None = None,
                   max_files: int | None = None, max_file_mb: int | None = None, scan: bool = True) -> Folder:
        """Add a folder to index, with its rules, and start scanning it."""
        self._require()
        root = check_folder(path, self.store.folders, self.settings.data_dir)
        folder = Folder(path=str(root), kinds=_kinds(kinds), exclude=exclude or [], max_files=max_files,
                        max_file_mb=max_file_mb)
        self.store.folders.append(folder)          # in place: the open Library shares this list
        self._changed()
        if scan:
            self.runner.scan()
        return folder

    def update_folder(self, folder_id: str, changes: dict[str, Any], *, scan: bool = True) -> Folder:
        """Change a folder's file kinds, exclusions or limits, and rescan."""
        folder = self._folder(folder_id)
        for key in ("kinds", "exclude", "max_files", "max_file_mb"):
            if key in changes:
                setattr(folder, key, _kinds(changes[key]) if key == "kinds" else changes[key])
        self._changed()
        if scan:
            self.runner.scan()                     # picks up newly included files and prunes excluded ones
        return folder

    def remove_folder(self, folder_id: str, *, forget: bool = True) -> None:
        """Stop indexing a folder; by default, also remove what was indexed from it."""
        folder = self._folder(folder_id)
        self.store.folders.remove(folder)
        self._changed()
        if forget and self.db_path.exists():
            self.runner.remove(folder.root)

    def set_preferences(self, changes: dict[str, Any]) -> Preferences:
        """Change how indexing runs (gentle or fast, only on power, watching, rescan interval)."""
        prefs = self.store.prefs
        for key, value in changes.items():
            if key in Preferences.__dataclass_fields__ and value is not None:
                setattr(prefs, key, value)
        self.store.save()
        self.runner.reload()
        self._watch()
        return prefs

    # ------------------------------------------------------------ internals
    def _require(self) -> None:
        if self.unavailable:
            raise LibraryUnavailable(self.unavailable)

    def _folder(self, folder_id: str) -> Folder:
        folder = self.store.get(folder_id)
        if folder is None:
            raise KeyError(folder_id)
        return folder

    def _changed(self) -> None:
        self.store.save()
        if self._lib is not None:
            self._lib.cfg.roots = [f.root for f in self.store.folders]
        self.runner.reload()
        self._watch()

    def _remember(self, state: dict[str, Any]) -> None:
        self.store.state.update(state)
        self.store.save()

    def _max_mb(self) -> int:
        from atlas.library.config import LibraryConfig
        return LibraryConfig(db_path=self.db_path).max_file_mb

    def _indexed_counts(self) -> dict[str, int]:
        if self._lib is None:
            return {}
        return {f.id: self._lib.store.count_under(str(f.root)) for f in self.store.folders}

    def _watch(self) -> None:
        """(Re)starts the file watcher on the current folders, if watching is on."""
        if self.unavailable or not self.runner.running:
            return
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None
        if not (self.store.prefs.watch and self.store.folders):
            return
        from watchdog.events import FileSystemEvent, FileSystemEventHandler
        from watchdog.observers import Observer

        runner = self.runner

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event: FileSystemEvent) -> None:
                if event.is_directory:
                    return
                for raw in (event.src_path, getattr(event, "dest_path", "")):
                    if raw and kind_of(Path(str(raw))):
                        runner.touch(Path(str(raw)))

        self._observer = Observer()
        for f in self.store.folders:
            if f.root.is_dir():
                self._observer.schedule(Handler(), str(f.root), recursive=True)
        self._observer.start()


def _kinds(kinds: list[str] | None) -> list[str]:
    if not kinds:
        return list(KINDS)
    unknown = set(kinds) - set(KINDS)
    if unknown:
        raise ValueError(f"unknown kinds {sorted(unknown)}; use {list(KINDS)}")
    return [k for k in KINDS if k in kinds]

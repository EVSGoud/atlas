"""Incremental indexing.

For each supported file under the roots:
    same size and mtime as stored          -> unchanged (no work)
    changed metadata but same sha256       -> touch (no work)
    new path, content of a vanished record -> rename (atoms and vectors kept)
    otherwise                              -> extract, embed, and replace in one transaction
Records whose files are gone (or no longer match their folder's rules) are removed. A failing file is
recorded and retried next scan. Each file commits on its own, so an interrupted scan resumes where it stopped.
Which files count is decided by the folder rules (folders.py); `plan()` lists them for the job runner.
"""
from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from atlas.library.config import LibraryConfig
from atlas.library.extract import Draft, Extractor
from atlas.library.folders import PRIORITY, Folder, kind_of
from atlas.library.models import ModelHub
from atlas.library.store import AtomRow, LibraryStore

log = logging.getLogger("atlas.library")


@dataclass
class ScanReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    renamed: list[tuple[str, str]] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    seconds: float = 0.0

    def summary(self) -> str:
        """The scan in one line: added, updated, renamed, removed, unchanged and failed, and how long it took."""
        return (f"{len(self.added)} added, {len(self.updated)} updated, {len(self.renamed)} renamed, "
                f"{len(self.removed)} removed, {self.unchanged} unchanged, {len(self.failed)} failed "
                f"in {self.seconds:.1f}s")


@dataclass
class Planned:
    path: Path
    size: int
    mtime: float
    kind: str


def sha256(path: Path) -> str:
    """A file's SHA-256, read in blocks."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class Indexer:
    def __init__(self, cfg: LibraryConfig, store: LibraryStore, hub: ModelHub) -> None:
        self.cfg, self.store, self.hub = cfg, store, hub
        self.extractor = Extractor(cfg, hub)

    # ------------------------------------------------------------------ discovery
    @property
    def folders(self) -> list[Folder]:
        """The folders to index: the configured ones, or the roots with the default rules."""
        return self.cfg.folders or [Folder(path=str(r)) for r in self.cfg.roots]

    def folder_of(self, path: Path) -> Folder | None:
        """The folder a path is in, or None."""
        return next((f for f in self.folders if path.is_relative_to(f.root)), None)

    def eligible(self, path: Path) -> bool:
        """Whether a file should be indexed (in a folder, a regular file, and allowed by the folder's rules)."""
        folder = self.folder_of(path)
        try:
            return folder is not None and path.is_file() and folder.eligible(path, path.stat().st_size, self.cfg.max_file_mb)
        except OSError:
            return False

    def root_of(self, path: Path) -> Path | None:
        """The folder root a path is in, or None."""
        folder = self.folder_of(path)
        return folder.root if folder else None

    def label(self, path: Path) -> str:
        """A file's name as results show it: its path inside its folder."""
        root = self.root_of(path)
        return path.relative_to(root).as_posix() if root else path.name

    def plan(self) -> list[Planned]:
        """Every file the folders' rules include (each folder capped to its newest max_files), quick kinds
        first and newest first within a kind, so the most useful files are searchable soonest."""
        out: list[Planned] = []
        for folder in self.folders:
            found = [Planned(p.resolve(), st.st_size, st.st_mtime, kind_of(p) or "documents")
                     for p, st in folder.walk(self.cfg.max_file_mb)]
            if folder.max_files is not None:
                found = sorted(found, key=lambda f: -f.mtime)[:folder.max_files]
            out += found
        return sorted(out, key=lambda f: (PRIORITY[f.kind], -f.mtime))

    def walk(self) -> Iterator[Path]:
        """Every file the next scan would look at."""
        for f in self.plan():
            yield f.path

    def is_current(self, f: Planned) -> bool:
        """Indexed already with this size and mtime (the cheap check; no hashing)."""
        rec = self.store.file_by_path(str(f.path))
        return bool(rec and rec.status == "ok" and rec.size == f.size and abs(rec.mtime - f.mtime) < 1e-6)

    # ------------------------------------------------------------------ scan
    def scan(self, progress: Callable[[str], None] | None = None) -> ScanReport:
        """Index every planned file that changed, then remove what's gone; the report."""
        t0, report = time.time(), ScanReport()
        planned = self.plan()
        for f in planned:
            self.index_file(f.path, report, progress)
        report.removed += self.prune({str(f.path) for f in planned})
        report.seconds = time.time() - t0
        return report

    def prune(self, seen: set[str]) -> list[str]:
        """Drops records under the folders that a complete plan didn't include (deleted, or now excluded)."""
        gone = [f.path for f in self.store.files() if f.path not in seen and self.root_of(Path(f.path)) is not None]
        for path in gone:
            self.store.delete_path(path)
        return gone

    def remove_under(self, root: Path) -> int:
        """Forgets every file under a folder that was removed from the library."""
        doomed = [f.path for f in self.store.files() if Path(f.path).is_relative_to(root)]
        for path in doomed:
            self.store.delete_path(path)
        return len(doomed)

    def index_path(self, path: Path, progress: Callable[[str], None] | None = None) -> ScanReport:
        """One path changed (from the watcher): index it, or drop it if it's gone."""
        report = ScanReport()
        p = path.resolve()
        if p.exists() and self.eligible(p):
            self.index_file(p, report, progress)
        elif not p.exists() and self.store.delete_path(str(p)):
            report.removed.append(str(p))
        return report

    def index_file(self, p: Path, report: ScanReport, progress: Callable[[str], None] | None = None) -> None:
        """Index one file: skipped if unchanged, a rename if its content is already known, otherwise extracted and stored."""
        st = p.stat()
        rec = self.store.file_by_path(str(p))
        if rec and rec.status == "ok" and rec.size == st.st_size and abs(rec.mtime - st.st_mtime) < 1e-6:
            report.unchanged += 1
            return
        digest = sha256(p)
        if rec and rec.status == "ok" and rec.sha256 == digest:
            self.store.touch(rec.id, st.st_mtime)
            report.unchanged += 1
            return
        if rec is None:
            moved = next((f for f in self.store.files_by_sha(digest)
                          if f.status == "ok" and not Path(f.path).exists()), None)
            if moved:
                self.store.rename(moved.id, str(p), st.st_mtime)
                report.renamed.append((moved.path, str(p)))
                if progress:
                    progress(f"  renamed  {self.label(p)}")
                return
        t1 = time.time()
        try:
            ex = self.extractor.extract(p, self.label(p))
            atoms = self._embed(ex.drafts)
            self.store.replace_file(path=str(p), size=st.st_size, mtime=st.st_mtime, sha256=digest, kind=ex.kind,
                                    route=ex.route, notes=ex.notes, seconds=round(time.time() - t1, 2), atoms=atoms)
            (report.updated if rec else report.added).append(str(p))
            if progress:
                progress(f"  {time.time() - t1:6.1f}s  {self.label(p):55} {ex.route.get('class', ex.kind)}")
        except Exception as e:  # one bad file must not stop the scan; it is retried next time
            log.exception("indexing %s failed", p)
            self.store.mark_failed(path=str(p), size=st.st_size, mtime=st.st_mtime, sha256=digest,
                                   kind=p.suffix.lower().lstrip("."), error=f"{type(e).__name__}: {e}")
            report.failed.append((str(p), str(e)))
            if progress:
                progress(f"  FAILED   {self.label(p)}: {e}")

    def _embed(self, drafts: list[Draft]) -> list[AtomRow]:
        texts = [d for d in drafts if d.text]
        images = [d for d in drafts if d.image is not None and d.image_vec is None]
        t_vecs: Any = self.hub.embed_text([d.text for d in texts]) if texts else []
        i_vecs: Any = self.hub.embed_images([d.image for d in images]) if images else []
        tv = {id(d): v for d, v in zip(texts, t_vecs)}
        iv = {id(d): v for d, v in zip(images, i_vecs)}
        return [AtomRow(kind=d.kind, text=d.text, page=d.page, locator=d.locator, blob=d.blob,
                        text_vec=tv.get(id(d)), image_vec=d.image_vec if d.image_vec is not None else iv.get(id(d)))
                for d in drafts]

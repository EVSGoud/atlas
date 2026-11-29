"""Which folders the library indexes and how: kinds of file, exclusions and caps per folder, plus the
indexing preferences. Saved as `<data_dir>/library.json`, so they can be read without loading any model.

Also the one place that decides whether a file is eligible, shared by the indexer and the estimates.
"""
from __future__ import annotations

import fnmatch
import json
import os
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from atlas.library.config import AUDIO_EXT, IMAGE_EXT, OFFICE_EXT, PDF_EXT, TEXT_EXT, VIDEO_EXT

KINDS: dict[str, set[str]] = {"documents": PDF_EXT | TEXT_EXT | OFFICE_EXT, "photos": IMAGE_EXT,
                              "audio": AUDIO_EXT, "video": VIDEO_EXT}
PRIORITY = {"documents": 0, "photos": 1, "audio": 2, "video": 3}      # quick, useful kinds are searchable first
FORMAT = 1                                                            # library.json layout version
BLOCKED_DIRS = {"appdata", "node_modules", "$recycle.bin", "__pycache__", "venv", "site-packages"}


def kind_of(path: Path) -> str | None:
    """Which kind of file this is (document, image, audio…), by its extension; None if the library doesn't read it."""
    ext = path.suffix.lower()
    return next((k for k, exts in KINDS.items() if ext in exts), None)


def blocked(name: str) -> bool:
    """Hidden and system folders are never indexed."""
    return name.startswith(".") or name.lower() in BLOCKED_DIRS


@dataclass
class Folder:
    path: str
    kinds: list[str] = field(default_factory=lambda: list(KINDS))
    exclude: list[str] = field(default_factory=list)      # globs on the path inside the folder, e.g. "drafts/*"
    max_files: int | None = None                           # index at most this many (the newest)
    max_file_mb: int | None = None                         # skip files bigger than this
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    added_at: float = field(default_factory=time.time)

    @property
    def root(self) -> Path:
        """The folder's path."""
        return Path(self.path)

    def eligible(self, path: Path, size: int, default_max_mb: int) -> bool:
        """Whether a file in this folder should be indexed: its kind, its size, and the folder's exclusions."""
        kind = kind_of(path)
        if kind is None or kind not in self.kinds:
            return False
        rel = path.relative_to(self.root)
        if any(blocked(p) for p in rel.parts[:-1]) or rel.name.startswith("."):
            return False
        posix = rel.as_posix()
        if any(fnmatch.fnmatch(posix, g) or fnmatch.fnmatch(rel.name, g) for g in self.exclude):
            return False
        return size <= (self.max_file_mb or default_max_mb) * 1_000_000

    def walk(self, default_max_mb: int) -> Iterator[tuple[Path, os.stat_result]]:
        """Eligible files with their stat, before the max_files cap."""
        for dirpath, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if not blocked(d)]
            for name in files:
                p = Path(dirpath) / name
                try:
                    st = p.stat()
                except OSError:
                    continue
                if self.eligible(p, st.st_size, default_max_mb):
                    yield p, st


@dataclass
class Preferences:
    mode: str = "gentle"                  # gentle: pause between files so the computer stays responsive | fast
    only_on_power: bool = False           # laptops: wait while running on battery
    batch_size: int = 50                  # files per batch; progress is saved after every file regardless
    watch: bool = True                    # re-index files as they change
    captions: bool = True                 # describe photos with Florence-2 (slower on CPU)
    rescan_hours: float = 24.0            # full catch-up scan this often (the watcher can miss events)


class FolderStore:
    """library.json: the folders, the preferences and whether a scan was left unfinished."""

    def __init__(self, path: Path, seed_roots: list[Path] | None = None) -> None:
        self.path = path
        self._lock = threading.Lock()          # the indexing thread and API requests both save
        self.folders: list[Folder] = []
        self.prefs = Preferences()
        self.state: dict[str, Any] = {"scan_pending": False, "paused": False, "last_scan_at": None}
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if raw.get("format", 1) > FORMAT:
                raise RuntimeError(f"{path} was written by a newer Atlas; update Atlas to open this library")
            self.folders = [Folder(**f) for f in raw.get("folders", [])]
            self.prefs = Preferences(**{k: v for k, v in raw.get("preferences", {}).items()
                                        if k in Preferences.__dataclass_fields__})
            self.state.update(raw.get("state", {}))
        elif seed_roots:                                       # ATLAS_LIBRARY_ROOTS from before this file existed
            self.folders = [Folder(path=str(Path(r).expanduser().resolve())) for r in seed_roots]
            self.state["scan_pending"] = True
            self.save()

    def save(self) -> None:
        """Write the folders and preferences to library.json (atomically)."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"format": FORMAT, "folders": [asdict(f) for f in self.folders],
                                       "preferences": asdict(self.prefs), "state": self.state}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)

    def get(self, folder_id: str) -> Folder | None:
        """A folder by id, or None."""
        return next((f for f in self.folders if f.id == folder_id), None)

    def folder_of(self, path: Path) -> Folder | None:
        """The folder a path is in, or None."""
        return next((f for f in self.folders if path.is_relative_to(f.root)), None)


def check_folder(raw: str, existing: list[Folder], data_dir: Path) -> Path:
    """A folder the user may add: exists, isn't a whole drive, isn't Atlas's data, doesn't overlap another."""
    p = Path(os.path.expandvars(raw.strip())).expanduser()
    if not p.is_absolute():
        raise ValueError("give the full path of the folder")
    p = p.resolve()
    if not p.is_dir():
        raise ValueError(f"{p} is not a folder")
    if p.parent == p:
        raise ValueError("pick a folder, not a whole drive")
    data = data_dir.resolve()
    if p.is_relative_to(data):
        raise ValueError("that folder holds Atlas's own data")
    if data.is_relative_to(p) and not any(blocked(part) for part in data.relative_to(p).parts):
        raise ValueError(f"Atlas's data folder ({data}) is inside it; pick a folder that doesn't contain it")
    if any(blocked(part) for part in p.parts[1:]):
        raise ValueError("hidden and system folders can't be indexed")
    for f in existing:
        if p == f.root or p.is_relative_to(f.root):
            raise ValueError(f"already covered by {f.path}")
        if f.root.is_relative_to(p):
            raise ValueError(f"{f.path} is inside it; remove that one first")
    return p


def estimate(folder: Folder, default_max_mb: int, time_limit_s: float = 3.0) -> dict[str, Any]:
    """How much a folder holds, counted quickly (stops after time_limit_s with a lower bound)."""
    t0, by_kind, complete = time.monotonic(), {k: {"files": 0, "mb": 0.0} for k in folder.kinds}, True
    for p, st in folder.walk(default_max_mb):
        k = kind_of(p)
        if k in by_kind:
            by_kind[k]["files"] += 1
            by_kind[k]["mb"] += st.st_size / 1e6
        if time.monotonic() - t0 > time_limit_s:
            complete = False
            break
    files = sum(v["files"] for v in by_kind.values())
    if folder.max_files:
        files = min(files, folder.max_files)
    return {"files": files, "mb": round(sum(v["mb"] for v in by_kind.values()), 1), "complete": complete,
            "by_kind": {k: {"files": v["files"], "mb": round(v["mb"], 1)} for k, v in by_kind.items()},
            "minutes": round(rough_seconds(by_kind) / 60, 1)}


# the models each kind of file needs (LibraryConfig.model_ids keys) and their download sizes, roughly
NEEDS_MODELS = {"documents": {"text", "rerank", "caption"}, "photos": {"text", "rerank", "image", "caption"},
                "audio": {"text", "rerank", "asr"}, "video": {"text", "rerank", "image", "caption", "asr"}}
MODEL_MB = {"text": 130, "rerank": 90, "image": 1500, "caption": 450, "asr": 1600}


def download_mb(kinds: list[str], model_ids: dict[str, str]) -> int:
    """About how much a first scan of these kinds downloads: the models not yet in the Hugging Face cache."""
    home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
    cache = Path(os.environ.get("HF_HUB_CACHE") or home / "hub")
    need = set().union(*(NEEDS_MODELS[k] for k in kinds)) if kinds else set()
    missing = [m for m in need if model_ids.get(m) and not (cache / f"models--{model_ids[m].replace('/', '--')}").is_dir()]
    return sum(MODEL_MB[m] for m in missing)


# rough GPU-class costs; CPUs are several times slower. Only for "about how long" before a first scan.
_SECONDS = {"documents": (0.6, 0.15), "photos": (0.5, 0.0), "audio": (0.0, 2.0), "video": (2.0, 1.2)}   # per file, per MB


def rough_seconds(by_kind: dict[str, dict[str, float]]) -> float:
    """A rough guess at how long indexing takes, from how many files of each kind and how many megabytes."""
    return sum(v["files"] * _SECONDS[k][0] + v["mb"] * _SECONDS[k][1] for k, v in by_kind.items())

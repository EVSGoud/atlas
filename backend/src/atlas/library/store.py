"""SQLite storage for the library: one file holds everything.

    files       one row per indexed file (path, size, mtime, sha256, how it was routed)
    atoms       searchable parts of a file: text chunk, table, OCR text, caption, tags, photo,
                figure. Locators (page, OCR boxes) and figure images are stored with them.
    atoms_fts   FTS5 keyword index over atoms.text, kept in sync by triggers
    vec_text    sqlite-vec cosine index for the text space    (atom_id -> float[d])
    vec_image   sqlite-vec cosine index for the image space   (atom_id -> float[d])
    meta        schema version, model ids and vector sizes

Writes for one file happen in one transaction, so a crash never leaves half a file indexed.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

SCHEMA_VERSION = "1"
_STOP = {"the", "and", "for", "how", "what", "where", "when", "which", "with", "from", "that", "this",
         "are", "was", "is", "a", "an", "of", "to", "in", "on", "my", "me", "i", "it", "much", "do", "does"}


class ModelMismatch(RuntimeError):
    """The database was built with other models; its vectors can't be compared with new ones."""


@dataclass
class AtomRow:
    kind: str                                   # chunk | table | ocr | caption | tags | photo | figure
    text: str = ""
    page: int | None = None
    locator: dict[str, Any] = field(default_factory=dict)
    blob: bytes | None = None                   # PNG of a figure cut out of a PDF
    text_vec: np.ndarray | None = None
    image_vec: np.ndarray | None = None


@dataclass
class FileRow:
    id: int
    path: str
    size: int
    mtime: float
    sha256: str
    kind: str
    route: dict[str, Any]
    notes: list[str]
    status: str
    error: str
    seconds: float
    indexed_at: float


class LibraryStore:
    def __init__(self, db_path: Path, model_ids: dict[str, str], dims: dict[str, int] | None = None) -> None:
        import sqlite_vec
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.path = db_path
        self.db = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.enable_load_extension(True)
        sqlite_vec.load(self.db)
        self.db.enable_load_extension(False)
        self.lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        self._init(model_ids, dims)

    # ================================================================ schema
    def _init(self, model_ids: dict[str, str], dims: dict[str, int] | None) -> None:
        with self.lock:                     # executescript commits on its own, so it runs outside tx()
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, mtime REAL NOT NULL,
                sha256 TEXT NOT NULL, kind TEXT NOT NULL, route TEXT NOT NULL DEFAULT '{}',
                notes TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                seconds REAL NOT NULL DEFAULT 0, indexed_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS files_sha ON files(sha256);
            CREATE TABLE IF NOT EXISTS atoms (
                id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
                kind TEXT NOT NULL, page INTEGER, text TEXT NOT NULL DEFAULT '', locator TEXT NOT NULL DEFAULT '{}',
                has_text_vec INTEGER NOT NULL DEFAULT 0, has_image_vec INTEGER NOT NULL DEFAULT 0, blob BLOB);
            CREATE INDEX IF NOT EXISTS atoms_file ON atoms(file_id);
            CREATE VIRTUAL TABLE IF NOT EXISTS atoms_fts USING fts5(
                text, content='atoms', content_rowid='id', tokenize='porter unicode61');
            CREATE TRIGGER IF NOT EXISTS atoms_ai AFTER INSERT ON atoms WHEN new.text != '' BEGIN
                INSERT INTO atoms_fts(rowid, text) VALUES (new.id, new.text); END;
            CREATE TRIGGER IF NOT EXISTS atoms_ad AFTER DELETE ON atoms WHEN old.text != '' BEGIN
                INSERT INTO atoms_fts(atoms_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
            """)
        with self.tx() as c:
            meta = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM meta")}
            if meta:
                if meta.get("schema") != SCHEMA_VERSION:
                    raise ModelMismatch(f"library schema {meta.get('schema')} != {SCHEMA_VERSION}; rebuild the index")
                stored = json.loads(meta["models"])
                # only the models that produce stored vectors must match; the rest can change freely
                changed = {k: (stored.get(k), model_ids.get(k)) for k in ("text", "image")
                           if stored.get(k) != model_ids.get(k)}
                if changed:
                    raise ModelMismatch(f"index was built with other models {changed}; rebuild the index")
                c.execute("UPDATE meta SET value = ? WHERE key = 'models'", (json.dumps({**stored, **model_ids}),))
                self.dims = json.loads(meta["dims"])
                return
            if dims is None:
                raise ValueError("a new library database needs the vector sizes")
            self.dims = dims
            c.execute(f"CREATE VIRTUAL TABLE vec_text USING vec0(atom_id INTEGER PRIMARY KEY, "
                      f"embedding float[{int(dims['text'])}] distance_metric=cosine)")
            c.execute(f"CREATE VIRTUAL TABLE vec_image USING vec0(atom_id INTEGER PRIMARY KEY, "
                      f"embedding float[{int(dims['image'])}] distance_metric=cosine)")
            c.executemany("INSERT INTO meta(key, value) VALUES (?, ?)", [
                ("schema", SCHEMA_VERSION), ("models", json.dumps(model_ids)), ("dims", json.dumps(dims)),
                ("created", time.strftime("%Y-%m-%d %H:%M:%S"))])

    @staticmethod
    def exists(db_path: Path) -> bool:
        """Whether a library database exists there and isn't empty."""
        return db_path.exists() and db_path.stat().st_size > 0

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """A write transaction (one at a time)."""
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def close(self) -> None:
        """Close the database."""
        with self.lock:
            self.db.close()

    # ================================================================ files
    @staticmethod
    def _file(r: sqlite3.Row) -> FileRow:
        return FileRow(id=r["id"], path=r["path"], size=r["size"], mtime=r["mtime"], sha256=r["sha256"], kind=r["kind"],
                       route=json.loads(r["route"]), notes=json.loads(r["notes"]), status=r["status"],
                       error=r["error"], seconds=r["seconds"], indexed_at=r["indexed_at"])

    def file_by_path(self, path: str) -> FileRow | None:
        """An indexed file by path, or None."""
        with self.lock:
            r = self.db.execute("SELECT * FROM files WHERE path = ?", (path,)).fetchone()
        return self._file(r) if r else None

    def file_by_id(self, file_id: int) -> FileRow | None:
        """An indexed file by id, or None."""
        with self.lock:
            r = self.db.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        return self._file(r) if r else None

    def files_by_sha(self, sha: str) -> list[FileRow]:
        """Indexed files with this content hash (to spot renames)."""
        with self.lock:
            return [self._file(r) for r in self.db.execute("SELECT * FROM files WHERE sha256 = ?", (sha,))]

    def count_under(self, root: str) -> int:
        """Files indexed inside a folder (the root plus a separator prefixes each path)."""
        prefix = root.rstrip("/\\") + ("\\" if "\\" in root else "/")
        with self.lock:
            return int(self.db.execute("SELECT count(*) FROM files WHERE substr(path, 1, ?) = ?",
                                       (len(prefix), prefix)).fetchone()[0])

    def files(self) -> list[FileRow]:
        """Every indexed file, by path."""
        with self.lock:
            return [self._file(r) for r in self.db.execute("SELECT * FROM files ORDER BY path")]

    def replace_file(self, *, path: str, size: int, mtime: float, sha256: str, kind: str, route: dict[str, Any],
                     notes: list[str], seconds: float, atoms: list[AtomRow]) -> int:
        """Insert or fully replace one file and all its atoms, vectors and keywords, atomically."""
        with self.tx() as c:
            old = c.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
            if old:
                self._delete_file(c, old["id"])
            cur = c.execute(
                "INSERT INTO files(path, size, mtime, sha256, kind, route, notes, status, seconds, indexed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'ok', ?, ?)",
                (path, size, mtime, sha256, kind, json.dumps(route), json.dumps(notes), seconds, time.time()))
            file_id = int(cur.lastrowid or 0)
            for a in atoms:
                aid = c.execute(
                    "INSERT INTO atoms(file_id, kind, page, text, locator, has_text_vec, has_image_vec, blob) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (file_id, a.kind, a.page, a.text, json.dumps(a.locator), int(a.text_vec is not None),
                     int(a.image_vec is not None), a.blob)).lastrowid
                if a.text_vec is not None:
                    c.execute("INSERT INTO vec_text(atom_id, embedding) VALUES (?, ?)", (aid, _f32(a.text_vec)))
                if a.image_vec is not None:
                    c.execute("INSERT INTO vec_image(atom_id, embedding) VALUES (?, ?)", (aid, _f32(a.image_vec)))
            return file_id

    def mark_failed(self, *, path: str, size: int, mtime: float, sha256: str, kind: str, error: str) -> None:
        """Remember a failure (so the UI can show it); the next scan retries the file."""
        with self.tx() as c:
            old = c.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
            if old:
                self._delete_file(c, old["id"])
            c.execute("INSERT INTO files(path, size, mtime, sha256, kind, status, error, indexed_at) "
                      "VALUES (?, ?, ?, ?, ?, 'failed', ?, ?)", (path, size, mtime, sha256, kind, error[:500], time.time()))

    def touch(self, file_id: int, mtime: float) -> None:
        """Record a file's new modification time (its content didn't change)."""
        with self.tx() as c:
            c.execute("UPDATE files SET mtime = ? WHERE id = ?", (mtime, file_id))

    def rename(self, file_id: int, new_path: str, mtime: float) -> None:
        """Same content at a new path: keep every atom and vector, just move the record."""
        with self.tx() as c:
            c.execute("DELETE FROM files WHERE path = ? AND id != ?", (new_path, file_id))
            c.execute("UPDATE files SET path = ?, mtime = ? WHERE id = ?", (new_path, mtime, file_id))

    def delete_path(self, path: str) -> bool:
        """Remove a file and everything indexed from it; whether it was there."""
        with self.tx() as c:
            r = c.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
            if r:
                self._delete_file(c, r["id"])
            return r is not None

    @staticmethod
    def _delete_file(c: sqlite3.Connection, file_id: int) -> None:
        ids = [r[0] for r in c.execute("SELECT id FROM atoms WHERE file_id = ?", (file_id,))]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            c.execute(f"DELETE FROM vec_text WHERE atom_id IN ({marks})", chunk)    # noqa: S608  only '?' marks
            c.execute(f"DELETE FROM vec_image WHERE atom_id IN ({marks})", chunk)   # noqa: S608
        c.execute("DELETE FROM atoms WHERE file_id = ?", (file_id,))                # triggers clean FTS
        c.execute("DELETE FROM files WHERE id = ?", (file_id,))

    # ================================================================ atoms
    def atom(self, atom_id: int) -> dict[str, Any] | None:
        """One indexed piece of a file (a chunk, a page, a frame…), or None."""
        with self.lock:
            r = self.db.execute("SELECT a.*, f.path FROM atoms a JOIN files f ON f.id = a.file_id WHERE a.id = ?",
                                (atom_id,)).fetchone()
        return _atom(r) if r else None

    def atoms(self, ids: list[int]) -> dict[int, dict[str, Any]]:
        """Indexed pieces by id."""
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        with self.lock:
            rows = self.db.execute(f"SELECT a.id, a.file_id, a.kind, a.page, a.text, a.locator, a.has_image_vec, "  # noqa: S608
                                   f"f.path FROM atoms a JOIN files f ON f.id = a.file_id WHERE a.id IN ({marks})", ids)
            return {r["id"]: _atom(r) for r in rows}

    def file_atoms(self, file_id: int, kinds: tuple[str, ...]) -> list[dict[str, Any]]:
        """A file's indexed pieces of the given kinds."""
        marks = ",".join("?" * len(kinds))
        with self.lock:
            rows = self.db.execute(f"SELECT a.id, a.file_id, a.kind, a.page, a.text, a.locator, a.has_image_vec, f.path "  # noqa: S608
                                   f"FROM atoms a JOIN files f ON f.id = a.file_id WHERE a.file_id = ? AND a.kind IN ({marks})",
                                   (file_id, *kinds))
            return [_atom(r) for r in rows]

    def blob(self, atom_id: int) -> bytes | None:
        """The image stored with a piece (a thumbnail, a frame), or None."""
        with self.lock:
            r = self.db.execute("SELECT blob FROM atoms WHERE id = ?", (atom_id,)).fetchone()
        return r["blob"] if r else None

    # ================================================================ retrieval
    def knn(self, space: str, vec: np.ndarray, k: int) -> list[tuple[int, float]]:
        """(atom_id, cosine similarity), best first."""
        table = {"text": "vec_text", "image": "vec_image"}[space]
        with self.lock:
            rows = self.db.execute(f"SELECT atom_id, distance FROM {table} WHERE embedding MATCH ? AND k = ?",  # noqa: S608
                                   (_f32(vec), k)).fetchall()
        return [(int(r[0]), 1.0 - float(r[1])) for r in rows]

    def keyword(self, query: str, k: int) -> list[tuple[int, float]]:
        """(atom_id, bm25 score — higher is better), best first. Any query term may match."""
        terms = [t for t in re.findall(r"\w+", query.lower()) if t not in _STOP]
        if not terms:
            return []
        match = " OR ".join(f'"{t}"' for t in terms)          # quoted: user text can't inject FTS syntax
        with self.lock:
            rows = self.db.execute("SELECT rowid, bm25(atoms_fts) AS s FROM atoms_fts WHERE atoms_fts MATCH ? "
                                   "ORDER BY s LIMIT ?", (match, k)).fetchall()
        return [(int(r[0]), -float(r[1])) for r in rows]

    def stats(self) -> dict[str, Any]:
        """Counts of files and pieces, and the models the index was built with."""
        with self.lock:
            one = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
            meta = {r["key"]: r["value"] for r in self.db.execute("SELECT key, value FROM meta")}
            return {"files": one("SELECT count(*) FROM files"),
                    "failed": one("SELECT count(*) FROM files WHERE status = 'failed'"),
                    "atoms": one("SELECT count(*) FROM atoms"),
                    # count(*) on an external-content FTS table reads the content table; docsize holds real rows
                    "fts_rows": one("SELECT count(*) FROM atoms_fts_docsize"),
                    "text_vectors": one("SELECT count(*) FROM vec_text"),
                    "image_vectors": one("SELECT count(*) FROM vec_image"),
                    "models": json.loads(meta.get("models", "{}")), "dims": json.loads(meta.get("dims", "{}")),
                    "db_path": str(self.path), "db_mb": round(self.path.stat().st_size / 1e6, 2)}


def _f32(v: np.ndarray) -> bytes:
    return np.asarray(v, dtype=np.float32).tobytes()


def _atom(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "file_id": r["file_id"], "path": r["path"], "kind": r["kind"], "page": r["page"],
            "text": r["text"], "locator": json.loads(r["locator"]), "has_image": bool(r["has_image_vec"])}

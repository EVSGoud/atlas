"""Back up and restore a local Atlas: one zip with everything in the data folder that matters.

    atlas.db      accounts, models, connections (credentials stay encrypted), policies, runs
    library.db    the file library's index (copied with SQLite's backup API, so a running app is fine)
    library.json  library folders and preferences
    keys.enc      only with a backup passphrase: the two local keys, encrypted with it (scrypt + Fernet).
                  Without them the saved API keys, app sign-ins, chats and audit details can be read only where
                  the OS keychain still holds the keys (this user on this computer).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

FORMAT = 1
DATABASES = ("atlas.db", "library.db")
FILES = ("library.json", "jwt.key.keychain", "fernet.key.keychain")    # markers name keychain entries (not secret)


def backup(data_dir: Path, dest: Path, *, keys: dict[str, str] | None = None, passphrase: str = "") -> dict[str, Any]:
    """Zip what matters in the data folder (Atlas's database, the library's index and folder settings) into `dest`,
    optionally with the encryption keys, which then need a passphrase."""
    if keys is not None and len(passphrase) < 8:
        raise ValueError("a backup that includes the keys needs a passphrase of at least 8 characters")
    included: list[str] = []
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".partial")
    with tempfile.TemporaryDirectory() as work, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name in DATABASES:
            if (data_dir / name).exists():
                copy = Path(work) / name
                src, out = sqlite3.connect(data_dir / name), sqlite3.connect(copy)
                with out:
                    src.backup(out)
                src.close()
                out.close()
                z.write(copy, name)
                included.append(name)
        for name in FILES:
            if (data_dir / name).exists():
                z.write(data_dir / name, name)
                included.append(name)
        if keys is not None:
            salt = os.urandom(16)
            z.writestr("keys.enc", json.dumps({"salt": salt.hex(), "keys": _fernet(passphrase, salt).encrypt(
                json.dumps(keys).encode()).decode()}))
            included.append("keys.enc")
        z.writestr("manifest.json", json.dumps({"format": FORMAT, "atlas": _version(), "created_at": time.time(),
                                                "files": included}, indent=1))
    os.replace(tmp, dest)
    dest.chmod(0o600)
    return {"path": str(dest), "files": included, "bytes": dest.stat().st_size}


def restore(archive: Path, data_dir: Path, *, passphrase: str = "", force: bool = False) -> dict[str, Any]:
    """Into an empty data folder (or over one with force). Returns what was restored and what to know."""
    with zipfile.ZipFile(archive) as z:
        manifest = json.loads(z.read("manifest.json"))
        if manifest.get("format", 0) > FORMAT:
            raise ValueError("this backup was made by a newer Atlas; update Atlas first")
        if data_dir.exists() and any(data_dir.iterdir()) and not force:
            raise ValueError(f"{data_dir} isn't empty; restore into a new folder (ATLAS_DATA_DIR) or use --force")
        names = set(z.namelist())
        keys = None
        if "keys.enc" in names:
            if not passphrase:
                raise ValueError("this backup includes the keys: give its passphrase")
            box = json.loads(z.read("keys.enc"))
            try:
                keys = json.loads(_fernet(passphrase, bytes.fromhex(box["salt"])).decrypt(box["keys"].encode()))
            except InvalidToken as e:
                raise ValueError("wrong backup passphrase") from e
        data_dir.mkdir(parents=True, exist_ok=True)
        for name in DATABASES + FILES:
            for suffix in ("-wal", "-shm"):
                (data_dir / (name + suffix)).unlink(missing_ok=True)
            if name in names:
                (data_dir / name).write_bytes(z.read(name))
    notes = []
    if keys:                       # key files; the next start moves them into this computer's keychain
        for marker in ("jwt.key.keychain", "fernet.key.keychain"):
            (data_dir / marker).unlink(missing_ok=True)
        for name, value in keys.items():
            (data_dir / name).write_text(value)
            (data_dir / name).chmod(0o600)
    elif "fernet.key.keychain" not in names:
        notes.append("the backup has no keys: add your model API keys and app sign-ins again after starting")
    else:
        notes.append("the keys stay in this computer's keychain; on another computer, back up with a passphrase")
    return {"restored": sorted(names & set(DATABASES + FILES)), "keys": bool(keys), "notes": notes}


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("atlas-assistant")
    except PackageNotFoundError:
        return "unknown"


def _fernet(passphrase: str, salt: bytes) -> Fernet:
    raw = hashlib.scrypt(passphrase.encode(), salt=salt, n=2 ** 15, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)
    return Fernet(base64.urlsafe_b64encode(raw))

"""Backup and restore of the local data folder."""
import sqlite3

import pytest

from atlas.services import backup


def data_folder(tmp_path):  # type: ignore[no-untyped-def]
    d = tmp_path / "data"
    d.mkdir()
    db = sqlite3.connect(d / "atlas.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE t (v TEXT)")
    db.execute("INSERT INTO t VALUES ('kept')")
    db.commit()                                        # left open, as in a running app (data still in the WAL)
    (d / "library.json").write_text('{"format": 1}')
    (d / "fernet.key.keychain").write_text("fernet.key:abc")
    (d / "launch.json").write_text("{}")
    return d, db


def test_backup_and_restore_round_trip_without_keys(tmp_path) -> None:
    d, db = data_folder(tmp_path)
    out = backup.backup(d, tmp_path / "b.zip")
    assert set(out["files"]) == {"atlas.db", "library.json", "fernet.key.keychain"}     # no launch token
    db.close()
    target = tmp_path / "restored"
    got = backup.restore(tmp_path / "b.zip", target)
    assert not got["keys"] and "keychain" in got["notes"][0]
    assert sqlite3.connect(target / "atlas.db").execute("SELECT v FROM t").fetchone() == ("kept",)
    with pytest.raises(ValueError, match="isn't empty"):
        backup.restore(tmp_path / "b.zip", target)


def test_keys_travel_only_under_a_passphrase(tmp_path) -> None:
    d, _ = data_folder(tmp_path)
    keys = {"jwt.key": "j" * 20, "fernet.key": "f" * 44}
    with pytest.raises(ValueError, match="passphrase"):
        backup.backup(d, tmp_path / "k.zip", keys=keys)
    backup.backup(d, tmp_path / "k.zip", keys=keys, passphrase="long enough")
    assert b"fffff" not in (tmp_path / "k.zip").read_bytes()
    with pytest.raises(ValueError, match="wrong backup passphrase"):
        backup.restore(tmp_path / "k.zip", tmp_path / "x", passphrase="nope nope")
    got = backup.restore(tmp_path / "k.zip", tmp_path / "y", passphrase="long enough")
    assert got["keys"] and (tmp_path / "y" / "fernet.key").read_text() == "f" * 44
    assert not (tmp_path / "y" / "fernet.key.keychain").exists()   # the next start moves the key into the keychain

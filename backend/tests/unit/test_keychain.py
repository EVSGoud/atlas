"""Local keys live in the OS keychain (a dict stands in for it here)."""
import pytest

from atlas.core import config
from atlas.core.config import Settings


@pytest.fixture
def keychain(monkeypatch):  # type: ignore[no-untyped-def]
    entries: dict[str, str] = {}
    monkeypatch.setattr(config._Keychain, "get", lambda self: entries.get(self.account))
    monkeypatch.setattr(config._Keychain, "put", lambda self, v: entries.__setitem__(self.account, v) is None)
    return entries


def test_keys_go_to_the_keychain_and_old_key_files_move_there(tmp_path, keychain) -> None:
    (tmp_path / "fernet.key").write_text("old-key")
    s = Settings(mode="local", data_dir=tmp_path, keychain=True)
    assert s.encryption_key == "old-key" and not (tmp_path / "fernet.key").exists()
    assert not (tmp_path / "jwt.key").exists() and len(keychain) == 2
    moved = tmp_path.parent / "moved"
    tmp_path.rename(moved)                                         # the entry follows the folder
    again = Settings(mode="local", data_dir=moved, keychain=True)
    assert (again.encryption_key, again.secret_key) == (s.encryption_key, s.secret_key)


def test_a_lost_keychain_entry_is_an_error_not_a_new_key(tmp_path, keychain) -> None:
    Settings(mode="local", data_dir=tmp_path, keychain=True)
    keychain.clear()
    with pytest.raises(ValueError, match="keychain"):
        Settings(mode="local", data_dir=tmp_path, keychain=True)


def test_without_a_keychain_keys_stay_private_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config._Keychain, "put", lambda self, v: False)
    s = Settings(mode="local", data_dir=tmp_path, keychain=True)
    assert (tmp_path / "fernet.key").read_text() == s.encryption_key
    assert not (tmp_path / "fernet.key.keychain").exists()

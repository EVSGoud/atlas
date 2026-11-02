"""The background indexing job, with a stand-in engine (no models): order, batches, pause/resume,
cancel, power, gentle mode, and resuming after a restart."""
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas.library.folders import Folder, FolderStore, Preferences, check_folder, estimate
from atlas.library.indexer import Planned
from atlas.library.jobs import IndexRunner


class FakeEngine:
    def __init__(self, files, current=()):
        self.files, self.current = files, set(current)
        self.indexed, self.pruned, self.gate = [], None, threading.Event()
        self.gate.set()

    def plan(self):
        return sorted(self.files, key=lambda f: ({"documents": 0, "photos": 1, "audio": 2, "video": 3}[f.kind], -f.mtime))

    def is_current(self, f):
        return f.path.name in self.current

    def index_file(self, p, report, progress=None):
        self.gate.wait(5)
        self.indexed.append(p.name)
        (report.failed.append((str(p), "broken")) if "bad" in p.name else report.added.append(str(p)))

    def index_path(self, path, progress=None):
        self.indexed.append(path.name)

    def prune(self, seen):
        self.pruned = seen
        return []

    def remove_under(self, root):
        return 0


def files(*names):
    kinds = {".pdf": "documents", ".jpg": "photos", ".mp3": "audio", ".mp4": "video"}
    return [Planned(Path(n), 1, float(i), kinds[Path(n).suffix]) for i, n in enumerate(names)]


def runner(engine, **prefs):
    states = []
    r = IndexRunner(lambda: engine, prefs=SimpleNamespace(**{**Preferences(mode="fast").__dict__, **prefs}),
                    on_battery=prefs.pop("battery", lambda: False), on_state=states.append)
    r.start()
    return r, states


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_quick_kinds_first_in_batches_then_prune():
    eng = FakeEngine(files("talk.mp4", "song.mp3", "pic.jpg", "a.pdf", "b.pdf", "bad.pdf"), current={"b.pdf"})
    r, states = runner(eng, batch_size=2)
    try:
        r.scan()
        assert wait_for(lambda: r.progress.finished_at)
        assert eng.indexed == ["bad.pdf", "a.pdf", "pic.jpg", "song.mp3", "talk.mp4"]   # b.pdf unchanged
        p = r.snapshot()
        assert (p["total"], p["done"], p["unchanged"], p["failed"], p["batches"]) == (5, 5, 1, 1, 3)
        assert p["recent_failures"][0]["error"] == "broken" and eng.pruned is not None
        assert states[0] == {"scan_pending": True} and states[-1]["scan_pending"] is False
    finally:
        r.stop()


def test_pause_resume_and_cancel():
    eng = FakeEngine(files(*(f"f{i}.pdf" for i in range(6))))
    r, states = runner(eng)
    try:
        r.pause()
        r.scan()
        assert wait_for(lambda: r.snapshot()["state"] == "paused") and eng.indexed == []
        assert {"paused": True} in states
        eng.gate.clear()
        r.resume()
        assert wait_for(lambda: r.progress.current)              # working on the first file
        r.cancel()
        eng.gate.set()
        assert wait_for(lambda: r.snapshot()["state"] == "idle")
        assert len(eng.indexed) < 6 and eng.pruned is None       # an unfinished pass never prunes
    finally:
        r.stop()


def test_waits_while_on_battery_when_asked():
    on_battery = [True]
    eng = FakeEngine(files("a.pdf"))
    r, _ = runner(eng, only_on_power=True, battery=lambda: on_battery[0])
    try:
        r.scan()
        assert wait_for(lambda: r.snapshot()["state"] == "waiting_for_power") and eng.indexed == []
    finally:
        r.stop()


def test_gentle_mode_rests_between_files(monkeypatch):
    eng = FakeEngine(files("a.pdf", "b.pdf"))
    rests = []
    r, _ = runner(eng, mode="gentle")
    monkeypatch.setattr(r, "_rest", rests.append)
    try:
        r.scan()
        assert wait_for(lambda: r.progress.finished_at) and len(rests) == 2
    finally:
        r.stop()


def test_watcher_changes_wait_for_quiet(tmp_path):
    eng = FakeEngine([])
    r, _ = runner(eng)
    r.debounce_s = 0.2
    try:
        r.touch(tmp_path / "new.pdf")
        assert eng.indexed == []
        assert wait_for(lambda: eng.indexed == ["new.pdf"])
    finally:
        r.stop()


# ---------------------------------------------------------------- folders and their rules
def test_folder_rules(tmp_path):
    root = tmp_path / "stuff"
    for rel in ("a.pdf", "b.jpg", "song.mp3", "drafts/x.pdf", ".hidden/y.pdf", "node_modules/z.pdf", "big.pdf"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"x" * (3_000_000 if rel == "big.pdf" else 10))
    f = Folder(path=str(root), kinds=["documents", "photos"], exclude=["drafts/*"], max_file_mb=2)
    assert sorted(p.name for p, _ in f.walk(4000)) == ["a.pdf", "b.jpg"]
    est = estimate(f, 4000)
    assert est["files"] == 2 and est["complete"] and est["by_kind"]["photos"]["files"] == 1


def test_which_folders_can_be_added(tmp_path, monkeypatch):
    import atlas.library.folders as folders
    monkeypatch.setattr(folders, "BLOCKED_DIRS", folders.BLOCKED_DIRS - {"appdata"})   # pytest's tmp is in AppData
    data = tmp_path / "atlas-data"
    data.mkdir()
    (tmp_path / "docs" / "inner").mkdir(parents=True)
    existing = [Folder(path=str((tmp_path / "docs").resolve()))]
    for raw, why in [("relative/path", "full path"), (str(tmp_path / "nope"), "not a folder"),
                     (str(data), "Atlas's own data"), (str(tmp_path), "data folder"),
                     (str(tmp_path / "docs" / "inner"), "already covered"), (tmp_path.anchor, "whole drive")]:
        with pytest.raises(ValueError, match=why):
            check_folder(raw, existing, data)


def test_folder_store_survives_restarts(tmp_path):
    s = FolderStore(tmp_path / "library.json", seed_roots=[tmp_path])
    assert s.folders[0].path == str(tmp_path.resolve()) and s.state["scan_pending"]    # ATLAS_LIBRARY_ROOTS seed
    s.prefs.mode, s.state["paused"] = "fast", True
    s.save()
    again = FolderStore(tmp_path / "library.json", seed_roots=[Path("/ignored")])
    assert again.prefs.mode == "fast" and again.state["paused"] and len(again.folders) == 1


def test_estimates_count_the_models_still_to_download(tmp_path, monkeypatch):
    from atlas.library.folders import download_mb
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    ids = {"text": "BAAI/bge-small-en-v1.5", "rerank": "x/rr", "image": "g/siglip", "caption": "f/cap", "asr": "o/w"}
    assert download_mb(["documents"], ids) == 130 + 90 + 450
    (tmp_path / "models--BAAI--bge-small-en-v1.5").mkdir()
    assert download_mb(["documents"], ids) == 90 + 450
    assert download_mb(["documents"], {**ids, "caption": ""}) == 90          # captions off: no Florence-2
    assert download_mb(["audio", "video"], ids) == 90 + 1500 + 450 + 1600

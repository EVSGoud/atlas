"""Indexing in a child process: controls reach it, progress and state come back, and a crash restarts it.
The child runs a stand-in engine (no models), loaded by name like the real one."""
import os
import time
from pathlib import Path

from atlas.library import worker
from atlas.library.folders import Folder, FolderStore
from atlas.library.indexer import Planned


class Engine:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir

    def plan(self):
        store = FolderStore(self.data_dir / "library.json")
        return [Planned(p, 1, 0.0, "documents") for f in store.folders for p in sorted(f.root.glob("*.txt"))]

    def is_current(self, f):
        return False

    def index_file(self, p, report, progress=None):
        if p.name == "crash.txt" and not (self.data_dir / "crashed").exists():
            (self.data_dir / "crashed").write_text("once")
            os._exit(3)                                        # like a native crash in torch
        time.sleep(0.05)
        report.added.append(str(p))

    def index_path(self, path, progress=None):
        pass

    def prune(self, seen):
        return []

    def remove_under(self, root):
        return 0


def fake(data_dir: Path):  # type: ignore[no-untyped-def]
    store = FolderStore(data_dir / "library.json")
    return (lambda: Engine(data_dir)), store, lambda: "test-device"


def wait_for(cond, timeout=30.0):  # type: ignore[no-untyped-def]
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def setup(tmp_path: Path, *names: str) -> tuple[Path, Path]:
    docs, data = tmp_path / "docs", tmp_path / "data"
    docs.mkdir()
    for n in names:
        (docs / n).write_text("x")
    store = FolderStore(data / "library.json")
    store.folders.append(Folder(path=str(docs)))
    store.prefs.mode = "fast"
    store.save()
    return docs, data


def test_scan_in_a_child_process_reports_back(tmp_path) -> None:
    _, data = setup(tmp_path, "a.txt", "b.txt", "c.txt")
    states: list[dict] = []
    proc = worker.IndexProcess(data, on_state=states.append, engine="tests.unit.test_library_worker:fake")
    proc.start()
    try:
        proc.scan()
        assert wait_for(lambda: proc.snapshot().get("finished_at") and proc.snapshot()["added"] == 3)
        assert proc.snapshot()["device"] == "test-device" and proc._proc.pid != os.getpid()
        assert {"scan_pending": False} .items() <= next(s for s in reversed(states) if "scan_pending" in s).items()
    finally:
        proc.stop()
    assert not proc._proc.is_alive()


def test_a_crashed_indexer_restarts_and_finishes(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(worker, "RESTARTS", (0.1, 0.1, 0.1))
    _, data = setup(tmp_path, "a.txt", "crash.txt", "z.txt")
    proc = worker.IndexProcess(data, on_state=lambda s: None, engine="tests.unit.test_library_worker:fake")
    proc.start()
    try:
        proc.scan()
        assert wait_for(lambda: len(proc.crashes) == 1)
        assert wait_for(lambda: proc.snapshot().get("finished_at") is not None and proc.snapshot()["state"] == "idle")
        assert proc.snapshot()["added"] == 3                   # the restarted scan redid everything not current
    finally:
        proc.stop()

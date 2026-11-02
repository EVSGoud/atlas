"""Library storage on a real SQLite file: FTS5 keywords, sqlite-vec KNN, atomic replace,
rename, delete, and the model-mismatch guard. Vectors are fixed so no models are needed."""
import numpy as np
import pytest

pytest.importorskip("sqlite_vec")

from atlas.library.store import AtomRow, LibraryStore, ModelMismatch  # noqa: E402

MODELS = {"text": "t-model", "image": "i-model", "caption": "", "rerank": "r-model"}
DIMS = {"text": 4, "image": 3}


def unit(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


def add(store, path, atoms, sha="s1"):
    return store.replace_file(path=path, size=10, mtime=1.0, sha256=sha, kind="text", route={}, notes=[],
                              seconds=0.1, atoms=atoms)


@pytest.fixture
def store(tmp_path):
    s = LibraryStore(tmp_path / "lib.db", MODELS, DIMS)
    yield s
    s.close()


def test_knn_keywords_and_stats(store):
    add(store, "/a.txt", [AtomRow("chunk", "security deposit of INR 50,000", text_vec=unit(1, 0, 0, 0)),
                          AtomRow("photo", image_vec=unit(0, 1, 0))])
    add(store, "/b.txt", [AtomRow("chunk", "monthly rent is paid by transfer", text_vec=unit(0, 1, 0, 0))], sha="s2")
    hits = store.knn("text", unit(0.9, 0.1, 0, 0), 2)
    assert [store.atom(a)["path"] for a, _ in hits] == ["/a.txt", "/b.txt"] and hits[0][1] > hits[1][1]
    assert store.atom(store.keyword("deposit", 5)[0][0])["path"] == "/a.txt"
    assert store.keyword('rent" OR 1=1 --', 5)                       # user text is quoted, not FTS syntax
    assert store.knn("image", unit(0, 1, 0), 1)[0][1] == pytest.approx(1.0, abs=1e-5)
    st = store.stats()
    assert (st["files"], st["atoms"], st["fts_rows"], st["text_vectors"], st["image_vectors"]) == (2, 3, 2, 2, 1)


def test_replace_is_atomic_and_cleans_everything(store):
    add(store, "/a.txt", [AtomRow("chunk", "old words here", text_vec=unit(1, 0, 0, 0))])
    with pytest.raises(Exception):                                   # wrong vector size -> whole write rolls back
        add(store, "/a.txt", [AtomRow("chunk", "new words", text_vec=np.ones(9, np.float32))], sha="s9")
    assert store.keyword("old", 5) and store.file_by_path("/a.txt").sha256 == "s1"
    add(store, "/a.txt", [AtomRow("chunk", "fresh content", text_vec=unit(0, 0, 1, 0))], sha="s2")
    assert not store.keyword("old", 5) and store.keyword("fresh", 5)
    st = store.stats()
    assert (st["atoms"], st["fts_rows"], st["text_vectors"]) == (1, 1, 1)


def test_rename_keeps_atoms_and_delete_removes_them(store):
    fid = add(store, "/old/name.txt", [AtomRow("chunk", "lease agreement", text_vec=unit(1, 0, 0, 0))])
    store.rename(fid, "/new/name.txt", 2.0)
    assert store.file_by_path("/old/name.txt") is None
    assert store.atom(store.keyword("lease", 1)[0][0])["path"] == "/new/name.txt"
    assert store.delete_path("/new/name.txt")
    st = store.stats()
    assert (st["files"], st["atoms"], st["fts_rows"], st["text_vectors"]) == (0, 0, 0, 0)


def test_failed_files_are_recorded_for_retry(store):
    store.mark_failed(path="/bad.pdf", size=1, mtime=1.0, sha256="x", kind="pdf", error="ValueError: broken xref")
    f = store.file_by_path("/bad.pdf")
    assert f.status == "failed" and "broken" in f.error and store.stats()["failed"] == 1


def test_ocr_respacing_fixes_run_together_words_but_not_codes():
    pytest.importorskip("wordninja")
    from atlas.library.layout import respace
    assert respace("Thedepositwillbereturnedwithin30daysofvacating,minusanydamages.") == \
        "The deposit will be returned within 30 days of vacating, minus any damages."
    assert respace("RESIDENTIALLEASEAGREEMENT") == "RESIDENTIAL LEASE AGREEMENT"
    for unchanged in ("GSTIN29ABCDE1234F1Z5", "mango-Rocket-7731", "Indiranagar, Bengaluru", "1. Rent is INR 32,000."):
        assert respace(unchanged) == unchanged


def test_reopening_with_other_models_is_refused(tmp_path):
    LibraryStore(tmp_path / "lib.db", MODELS, DIMS).close()
    LibraryStore(tmp_path / "lib.db", {**MODELS, "rerank": "another-reranker", "asr": "whisper-x"}).close()  # no vectors
    with pytest.raises(ModelMismatch):
        LibraryStore(tmp_path / "lib.db", {**MODELS, "text": "other-embedder"})

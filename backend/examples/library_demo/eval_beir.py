"""Evaluate the library's text retrieval on a public benchmark (BEIR SciFact) so it can be compared
with published results. Uses the production code: LibraryStore (SQLite + FTS5 + sqlite-vec),
the bge text model, the Searcher's rank fusion and its cross-encoder reranker.

    python examples/library_demo/eval_beir.py ~/atlas-trial/beir/scifact

Reports nDCG@10 and Recall@10/@100 for: keywords only (FTS5 BM25), vectors only (bge), hybrid
(rank fusion), and hybrid + rerank (what Atlas runs).
"""
from __future__ import annotations

import asyncio
import csv
import json
import math
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from atlas.library.config import LibraryConfig  # noqa: E402
from atlas.library.models import ModelHub  # noqa: E402
from atlas.library.search import Searcher  # noqa: E402
from atlas.library.store import AtomRow, LibraryStore  # noqa: E402


def load(folder: Path) -> tuple[dict[str, str], dict[str, str], dict[str, set[str]]]:
    corpus = {}
    for line in (folder / "corpus.jsonl").read_text(encoding="utf-8").splitlines():
        d = json.loads(line)
        corpus[str(d["_id"])] = f"{d.get('title', '')}. {d.get('text', '')}".strip()
    queries = {str(json.loads(x)["_id"]): json.loads(x)["text"]
               for x in (folder / "queries.jsonl").read_text(encoding="utf-8").splitlines()}
    qrels: dict[str, set[str]] = {}
    with (folder / "qrels" / "test.tsv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if int(row["score"]) > 0:
                qrels.setdefault(str(row["query-id"]), set()).add(str(row["corpus-id"]))
    return corpus, {q: queries[q] for q in qrels}, qrels


def ndcg10(ranked: list[str], relevant: set[str]) -> float:
    dcg = sum(1 / math.log2(i + 2) for i, d in enumerate(ranked[:10]) if d in relevant)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(relevant), 10)))
    return dcg / ideal if ideal else 0.0


def recall(ranked: list[str], relevant: set[str], k: int) -> float:
    return len(set(ranked[:k]) & relevant) / len(relevant)


async def main(folder: Path) -> None:
    corpus, queries, qrels = load(folder)
    tmp = Path(tempfile.mkdtemp())
    cfg = LibraryConfig(db_path=tmp / "beir.db", roots=[tmp])
    hub = ModelHub(cfg)
    store = LibraryStore(cfg.db_path, cfg.model_ids, {"text": hub.text_dim, "image": 768})
    t0 = time.time()
    ids = list(corpus)
    for i in range(0, len(ids), 256):
        batch = ids[i:i + 256]
        vecs = hub.embed_text([corpus[d] for d in batch])
        for d, v in zip(batch, vecs):
            store.replace_file(path=f"beir/{d}", size=0, mtime=0, sha256=d, kind="text", route={}, notes=[], seconds=0,
                               atoms=[AtomRow("chunk", corpus[d], text_vec=v)])
    index_s = time.time() - t0
    doc_of = {r[0]: r[1].removeprefix("beir/") for r in store.db.execute("SELECT id, path FROM files")}
    atom_doc = {r[0]: doc_of[r[1]] for r in store.db.execute("SELECT id, file_id FROM atoms")}
    searcher = Searcher(store, hub)

    runs: dict[str, dict[str, list[str]]] = {"keywords (FTS5 BM25)": {}, "vectors (bge-small)": {},
                                             "hybrid (rank fusion)": {}, "hybrid + rerank (Atlas)": {}}
    t1 = time.time()
    for qid, q in queries.items():
        runs["keywords (FTS5 BM25)"][qid] = [atom_doc[a] for a, _ in store.keyword(q, 100)]
        runs["vectors (bge-small)"][qid] = [atom_doc[a] for a, _ in store.knn("text", hub.embed_text([q], query=True)[0], 100)]
        for name, rerank in (("hybrid (rank fusion)", False), ("hybrid + rerank (Atlas)", True)):
            out = searcher.search(q, k=100, rerank=rerank, candidates=100 if not rerank else 30)
            runs[name][qid] = [Path(r["path"]).name for r in out["results"]]
    search_s = time.time() - t1

    print(f"BEIR SciFact: {len(corpus)} documents, {len(queries)} test queries · device {hub.device} · "
          f"indexing {index_s:.0f}s · all searches {search_s:.0f}s")
    print(f"{'method':28} {'nDCG@10':>8} {'R@10':>7} {'R@100':>7}")
    results = {}
    for name, run in runs.items():
        n = sum(ndcg10(run[q], qrels[q]) for q in queries) / len(queries)
        r10 = sum(recall(run[q], qrels[q], 10) for q in queries) / len(queries)
        r100 = sum(recall(run[q], qrels[q], 100) for q in queries) / len(queries)
        results[name] = {"ndcg@10": round(n, 3), "recall@10": round(r10, 3), "recall@100": round(r100, 3)}
        print(f"{name:28} {n:8.3f} {r10:7.3f} {r100:7.3f}")
    (tmp / "results.json").write_text(json.dumps(results, indent=1))
    print(f"results: {tmp / 'results.json'}")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]).expanduser()))

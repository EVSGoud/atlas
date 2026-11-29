"""Hybrid retrieval over the library.

1. The query is embedded twice: into the text space (bge) and the image space (SigLIP text tower).
2. Three ranked lists: text-space KNN, image-space KNN, FTS5 keywords. Each space keeps its own
   list because raw scores aren't comparable across spaces (the modality gap).
3. Reciprocal rank fusion, then atoms are grouped by file (best atom + a capped bonus).
4. The top candidates are reranked by a cross-encoder reading the query next to each file's best
   evidence (chunk, OCR text, caption); the final score blends rerank and fusion.
"""
from __future__ import annotations

import re
import time
from typing import Any

import numpy as np

from atlas.library.models import ModelHub
from atlas.library.store import LibraryStore

TEXT_MIN_COS = 0.5           # below this a text-space hit is noise for bge-small
IMAGE_MIN_PROB = 0.02        # SigLIP p(match); unrelated images sit near 0
RRF_K = 60
EVIDENCE_KINDS = ("caption", "ocr", "transcript", "chunk", "table", "tags")


class Searcher:
    def __init__(self, store: LibraryStore, hub: ModelHub) -> None:
        self.store, self.hub = store, hub

    def search(self, query: str, k: int = 10, *, rerank: bool = True, candidates: int = 20) -> dict[str, Any]:
        """Find files by what's in them: keywords, text meaning and image meaning merged, then reranked; each result
        points inside its file."""
        t0 = time.time()
        q = query.strip()
        q_text = self.hub.embed_text([q], query=True)[0]
        q_img = self.hub.embed_image_queries([q])[0]
        image_hits = self.store.knn("image", q_img, 40)
        probs = self.hub.match_prob(np.array([s for _, s in image_hits])) if image_hits else np.zeros(0)
        lists: dict[str, list[tuple[int, float]]] = {
            "text": [(a, s) for a, s in self.store.knn("text", q_text, 40) if s >= TEXT_MIN_COS],
            "keyword": self.store.keyword(q, 40),
            "image": [(a, float(p)) for (a, _), p in zip(image_hits, probs) if p >= IMAGE_MIN_PROB],
        }
        weights = {"text": 1.0, "image": 1.0, "keyword": 2.0 if re.search(r"\d", q) else 1.0}   # codes: exact match
        fused: dict[int, float] = {}
        why: dict[int, dict[str, Any]] = {}
        for space, hits in lists.items():
            for rank, (aid, score) in enumerate(hits):
                fused[aid] = fused.get(aid, 0.0) + weights[space] / (RRF_K + rank)
                why.setdefault(aid, {})[space] = {"rank": rank + 1, "score": round(score, 4)}
        atoms = self.store.atoms(list(fused))

        files: dict[int, dict[str, Any]] = {}
        for aid, s in sorted(fused.items(), key=lambda kv: -kv[1]):
            a = atoms.get(aid)
            if a is None:
                continue
            f = files.setdefault(a["file_id"], {"fused": 0.0, "atoms": [], "via": {}, "path": a["path"]})
            if len(f["atoms"]) < 3:                     # capped: many weak hits can't outvote one strong one
                f["fused"] += s if not f["atoms"] else 0.3 * s
            f["atoms"].append({**a, "via": why[aid]})
            for space, hit in why[aid].items():
                f["via"].setdefault(space, hit)
        ranked = sorted(files.items(), key=lambda kv: -kv[1]["fused"])[:candidates]

        if rerank and ranked:
            evidence = [self._evidence(fid, f) for fid, f in ranked]
            ce = 1 / (1 + np.exp(-self.hub.rerank(q, evidence)))            # cross-encoder logits -> 0..1
            top_fused = max(f["fused"] for _, f in ranked)
            for (_, f), s, ev in zip(ranked, ce, evidence):
                f["rerank"] = round(float(s), 4)
                f["score"] = 0.6 * float(s) + 0.4 * f["fused"] / top_fused
                f["evidence"] = ev[:300]
            ranked.sort(key=lambda kv: -kv[1]["score"])
        else:
            for _, f in ranked:
                f["score"] = f["fused"]

        results = []
        for fid, f in ranked[:k]:
            rec = self.store.file_by_id(fid)
            if rec is None:
                continue
            best = next((a for a in f["atoms"] if a["text"]), f["atoms"][0])
            visual = next((a for a in f["atoms"] if a["has_image"]), None)
            results.append({"file_id": fid, "path": rec.path, "kind": rec.kind, "route": rec.route, "notes": rec.notes,
                            "score": round(f["score"], 4), "fused": round(f["fused"], 5), "rerank": f.get("rerank"),
                            "via": f["via"], "best": best, "visual": visual, "matched_parts": len(f["atoms"])})
        return {"query": q, "ms": round((time.time() - t0) * 1000), "results": results,
                "lists": {s: len(h) for s, h in lists.items()}}

    def _evidence(self, file_id: int, f: dict[str, Any]) -> str:
        """What the reranker reads for a file: its matched text atoms, plus caption/tags for images."""
        parts = [a["text"] for a in f["atoms"] if a["text"]][:2]
        if not any(a["kind"] in ("caption", "tags") for a in f["atoms"][:2]):
            parts += [a["text"] for a in self.store.file_atoms(file_id, ("caption",))][:1]
        if not parts:
            parts = [a["text"] for a in self.store.file_atoms(file_id, EVIDENCE_KINDS)][:2]
        return "\n".join(p.split(" › ", 1)[-1] for p in parts)[:1500]

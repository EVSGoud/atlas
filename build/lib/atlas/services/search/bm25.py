"""Small dependency-free BM25 (Okapi) index."""
from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = {"a", "an", "the", "to", "of", "for", "and", "or", "in", "on", "my", "me", "i",
         "is", "it", "this", "that", "with", "by", "from", "at", "be", "as", "your", "you"}


def tokenize(text: str) -> list[str]:
    out = []
    for t in _TOKEN.findall(text.lower()):
        if t in _STOP:
            continue
        if len(t) > 4 and t.endswith("s"):   # crude plural folding: slots -> slot
            t = t[:-1]
        out.append(t)
    return out


class BM25Index:
    def __init__(self, k1: float = 1.4, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.docs: dict[str, Counter] = {}
        self.lengths: dict[str, int] = {}
        self.df: Counter = Counter()

    def upsert(self, doc_id: str, text: str) -> None:
        if doc_id in self.docs:
            self.remove(doc_id)
        toks = tokenize(text)
        tf = Counter(toks)
        self.docs[doc_id] = tf
        self.lengths[doc_id] = len(toks)
        for term in tf:
            self.df[term] += 1

    def remove(self, doc_id: str) -> None:
        tf = self.docs.pop(doc_id, None)
        self.lengths.pop(doc_id, None)
        if tf:
            for term in tf:
                self.df[term] -= 1
                if self.df[term] <= 0:
                    del self.df[term]

    def search(self, query: str, allowed: set[str] | None = None, k: int = 30) -> list[tuple[str, float]]:
        q = tokenize(query)
        if not q or not self.docs:
            return []
        n = len(self.docs)
        avgdl = sum(self.lengths.values()) / n
        scores: dict[str, float] = {}
        for doc_id, tf in self.docs.items():
            if allowed is not None and doc_id not in allowed:
                continue
            dl = self.lengths[doc_id]
            s = 0.0
            for term in q:
                f = tf.get(term, 0)
                if not f:
                    continue
                idf = math.log(1 + (n - self.df[term] + 0.5) / (self.df[term] + 0.5))
                s += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / avgdl))
            if s > 0:
                scores[doc_id] = s
        return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:k]

"""Small dependency-free BM25 (Okapi) index."""
from __future__ import annotations

import math
from collections import Counter

from atlas.domain.text import tokenize

__all__ = ["BM25Index", "tokenize"]


class BM25Index:
    def __init__(self, k1: float = 1.4, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.docs: dict[str, Counter] = {}
        self.lengths: dict[str, int] = {}
        self.df: Counter = Counter()

    def upsert(self, doc_id: str, text: str) -> None:
        """Index a document's words, replacing it if it was there."""
        if doc_id in self.docs:
            self.remove(doc_id)
        toks = tokenize(text)
        tf = Counter(toks)
        self.docs[doc_id] = tf
        self.lengths[doc_id] = len(toks)
        for term in tf:
            self.df[term] += 1

    def remove(self, doc_id: str) -> None:
        """Take a document out of the index."""
        tf = self.docs.pop(doc_id, None)
        self.lengths.pop(doc_id, None)
        if tf:
            for term in tf:
                self.df[term] -= 1
                if self.df[term] <= 0:
                    del self.df[term]

    def search(self, query: str, allowed: set[str] | None = None, k: int = 30) -> list[tuple[str, float]]:
        """The documents that best match a query by keywords, best first, optionally only among `allowed`."""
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

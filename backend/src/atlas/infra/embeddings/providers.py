"""Embedding providers. Each has a `space` id ("provider:model"); vectors from different
spaces are never compared, so users can switch or bring their own embedding model."""
from __future__ import annotations

import hashlib
import math
from typing import Literal, Protocol

import httpx

from atlas.domain.text import tokenize

Kind = Literal["document", "query"]


class EmbeddingError(Exception):
    pass


class Embedder(Protocol):
    space: str

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]:
        """A vector for each text; `kind` says whether they're documents or a search query."""


class HashingEmbedder:
    """Offline fallback: signed feature hashing of words, word pairs and character
    trigrams. Captures overlap and spelling variants, not true meaning; configure a real
    embedding model for semantic search."""

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim
        self.space = f"hashing:v1-{dim}"

    def _features(self, text: str) -> list[str]:
        toks = tokenize(text)
        feats = list(toks) + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
        for t in toks:
            padded = f"#{t}#"
            feats += [padded[i:i + 3] for i in range(len(padded) - 2)]
        return feats

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]:
        """A vector for each text from hashed words, word pairs and character trigrams: no model needed, but no real
        meaning either."""
        out = []
        for text in texts:
            v = [0.0] * self.dim
            for f in self._features(text):
                h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
                v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / norm for x in v])
        return out


class _HttpEmbedder:
    batch = 64

    def __init__(self, *, base_url: str, model: str, api_key: str = "",
                 client: httpx.AsyncClient | None = None, provider: str = "openai_compatible") -> None:
        self.base_url, self.model, self.api_key = base_url.rstrip("/"), model, api_key
        self.client = client or httpx.AsyncClient(timeout=60)
        self.space = f"{provider}:{model}"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    async def _post(self, body: dict) -> dict:  # type: ignore[type-arg]
        try:
            r = await self.client.post(f"{self.base_url}/embeddings", json=body, headers=self._headers())
        except httpx.HTTPError as e:
            raise EmbeddingError(f"cannot reach embedding endpoint: {e}") from e
        if r.status_code >= 400:
            raise EmbeddingError(f"embedding endpoint returned {r.status_code}: {r.text[:200]}")
        return r.json()  # type: ignore[no-any-return]


class OpenAICompatEmbedder(_HttpEmbedder):
    """OpenAI /v1/embeddings and every server that copies it (Ollama, LM Studio, vLLM,
    Together, Fireworks, Mistral, Jina, LiteLLM, Azure via a proxy…)."""

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]:
        """Vectors from an OpenAI-style embeddings API, in batches."""
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            data = await self._post({"model": self.model, "input": texts[i:i + self.batch]})
            rows = sorted(data["data"], key=lambda d: d.get("index", 0))
            out += [list(map(float, d["embedding"])) for d in rows]
        return out


class VoyageEmbedder(_HttpEmbedder):
    def __init__(self, *, model: str = "voyage-3.5", api_key: str, base_url: str = "",
                 client: httpx.AsyncClient | None = None) -> None:
        super().__init__(base_url=base_url or "https://api.voyageai.com/v1", model=model, api_key=api_key,
                         client=client, provider="voyage")

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]:
        """Vectors from Voyage's embeddings API, in batches, marked as documents or a query."""
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            data = await self._post({"model": self.model, "input": texts[i:i + self.batch], "input_type": kind})
            out += [list(map(float, d["embedding"])) for d in sorted(data["data"], key=lambda d: d.get("index", 0))]
        return out


class LocalEmbedder:
    """A real embedding model running on this machine (sentence-transformers, e.g. bge-small):
    semantic search with no API key and nothing leaving the laptop. Needs the `library` extra."""

    _models: dict[str, object] = {}

    def __init__(self, model: str = "BAAI/bge-small-en-v1.5") -> None:
        self.model = model or "BAAI/bge-small-en-v1.5"
        self.space = f"local:{self.model}"

    def _load(self):  # type: ignore[no-untyped-def]
        if self.model not in self._models:
            from sentence_transformers import SentenceTransformer
            self._models[self.model] = SentenceTransformer(self.model)
        return self._models[self.model]

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]:
        """Vectors from a sentence-transformers model on this computer (loaded on first use)."""
        import asyncio
        if kind == "query" and "bge" in self.model.lower():
            texts = ["Represent this sentence for searching relevant passages: " + t for t in texts]
        m = self._load()
        vecs = await asyncio.to_thread(m.encode, texts, normalize_embeddings=True, batch_size=64,  # type: ignore[attr-defined]
                                       show_progress_bar=False)
        return [list(map(float, v)) for v in vecs]

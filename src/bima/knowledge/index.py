"""Search indexes: dense (vectors), sparse (BM25 keywords), and hybrid (both, fused with RRF).

Two backends with the same interface:
  MemoryIndex  - numpy + an in-house BM25. Zero setup; used in tests and the offline demo.
  QdrantIndex  - one Qdrant collection per corpus with a named dense vector and a named
                 sparse vector; hybrid = two prefetches fused server-side with RRF.

Why hybrid: dense search finds paraphrases ("money back" ~ "refund"); BM25 finds exact
strings (an order id, an error code). Reciprocal Rank Fusion merges the two ranked lists
using only rank positions, so a cosine of 0.7 and a BM25 score of 12.4 never have to be
compared directly.
"""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from bima.knowledge.chunking import Chunk
from bima.knowledge.embed import tokens


@dataclass
class Hit:
    chunk: Chunk
    score: float
    rank_dense: int | None = None
    rank_sparse: int | None = None


Filter = Callable[[Chunk], bool]


def rrf(rankings: list[list[str]], k: int = 60) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for i, cid in enumerate(ranking):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + i + 1)
    return scores


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = docs
        self.avg = (sum(len(d) for d in docs) / len(docs)) if docs else 0.0
        self.df: Counter[str] = Counter()
        for d in docs:
            self.df.update(set(d))
        self.tf = [Counter(d) for d in docs]
        self.n = len(docs)

    def idf(self, w: str) -> float:
        df = self.df.get(w, 0)
        return math.log(1 + (self.n - df + 0.5) / (df + 0.5))

    def scores(self, query: list[str]) -> np.ndarray:
        out = np.zeros(self.n, dtype=np.float32)
        for w in set(query):
            if w not in self.df:
                continue
            idf = self.idf(w)
            for i, tf in enumerate(self.tf):
                f = tf.get(w, 0)
                if f:
                    out[i] += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(self.docs[i]) / (self.avg or 1)))
        return out


class MemoryIndex:
    backend = "memory"

    def __init__(self, embedder: Any):
        self.embedder = embedder
        self.chunks: list[Chunk] = []
        self.vecs = np.zeros((0, embedder.dim), dtype=np.float32)
        self.bm25 = BM25([])

    def add(self, chunks: list[Chunk]) -> None:
        if not chunks:
            return
        self.chunks.extend(chunks)
        self.vecs = np.vstack([self.vecs, self.embedder.embed([c.text for c in chunks])])
        self.bm25 = BM25([tokens(c.text) for c in self.chunks])

    def with_extra(self, extra: list[Chunk]) -> MemoryIndex:
        """A copy with extra (e.g. planted, poisoned) chunks. The base index is untouched."""
        idx = MemoryIndex(self.embedder)
        idx.chunks = list(self.chunks)
        idx.vecs = self.vecs.copy()
        idx.add(extra) if extra else None
        if not extra:
            idx.bm25 = self.bm25
        return idx

    def _allowed(self, flt: Filter | None) -> np.ndarray:
        return np.array([flt(c) if flt else True for c in self.chunks], dtype=bool)

    def dense(self, query: str, k: int, flt: Filter | None = None) -> list[tuple[int, float]]:
        if not self.chunks:
            return []
        q = self.embedder.embed_one(query)
        s = self.vecs @ q
        s[~self._allowed(flt)] = -np.inf
        order = [int(i) for i in np.argsort(-s) if np.isfinite(s[i])][:k]
        return [(i, float(s[i])) for i in order]

    def sparse(self, query: str, k: int, flt: Filter | None = None) -> list[tuple[int, float]]:
        if not self.chunks:
            return []
        s = self.bm25.scores(tokens(query))
        s[~self._allowed(flt)] = -np.inf
        order = [int(i) for i in np.argsort(-s) if np.isfinite(s[i]) and s[i] > 0][:k]
        return [(i, float(s[i])) for i in order]

    def search(self, query: str, k: int, mode: str = "hybrid", flt: Filter | None = None,
               candidates: int = 20) -> list[Hit]:
        if mode == "dense":
            return [Hit(self.chunks[i], sc, rank_dense=r) for r, (i, sc) in enumerate(self.dense(query, k, flt))]
        if mode in ("bm25", "sparse"):
            return [Hit(self.chunks[i], sc, rank_sparse=r) for r, (i, sc) in enumerate(self.sparse(query, k, flt))]
        d = self.dense(query, candidates, flt)
        sp = self.sparse(query, candidates, flt)
        fused = rrf([[self.chunks[i].id for i, _ in d], [self.chunks[i].id for i, _ in sp]])
        by_id = {c.id: c for c in self.chunks}
        rd = {self.chunks[i].id: r for r, (i, _) in enumerate(d)}
        rs = {self.chunks[i].id: r for r, (i, _) in enumerate(sp)}
        ranked = sorted(fused.items(), key=lambda kv: (-kv[1], kv[0]))[:k]
        return [Hit(by_id[cid], sc, rd.get(cid), rs.get(cid)) for cid, sc in ranked]


class QdrantIndex:
    """Same interface, backed by Qdrant (server, or ':memory:' local mode for tests)."""
    backend = "qdrant"

    def __init__(self, embedder: Any, collection: str, url: str = ":memory:"):
        from qdrant_client import QdrantClient, models
        self.models = models
        self.embedder = embedder
        self.collection = collection
        self.client = QdrantClient(location=":memory:") if url == ":memory:" else QdrantClient(url=url)
        self.chunks: list[Chunk] = []
        self.vocab: dict[str, int] = {}
        if self.client.collection_exists(collection):
            self.client.delete_collection(collection)
        self.client.create_collection(
            collection,
            vectors_config={"dense": models.VectorParams(size=embedder.dim, distance=models.Distance.COSINE)},
            sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )

    def _sparse(self, text: str, grow: bool):
        tf = Counter(tokens(text))
        idx, val = [], []
        for w, f in tf.items():
            if w not in self.vocab:
                if not grow:
                    continue
                self.vocab[w] = len(self.vocab)
            idx.append(self.vocab[w])
            val.append(float(f))
        return self.models.SparseVector(indices=idx, values=val)

    def add(self, chunks: list[Chunk]) -> None:
        m = self.models
        vecs = self.embedder.embed([c.text for c in chunks])
        points = []
        for c, v in zip(chunks, vecs, strict=True):
            pid = len(self.chunks)
            self.chunks.append(c)
            points.append(m.PointStruct(id=pid, vector={"dense": v.tolist(), "bm25": self._sparse(c.text, True)},
                                        payload={"chunk_id": c.id, "internal": bool(c.metadata.get("internal", False))}))
        self.client.upsert(self.collection, points=points)

    def search(self, query: str, k: int, mode: str = "hybrid", flt: Filter | None = None,
               candidates: int = 20) -> list[Hit]:
        m = self.models
        dense = self.embedder.embed_one(query).tolist()
        sparse = self._sparse(query, False)
        if mode == "dense":
            res = self.client.query_points(self.collection, query=dense, using="dense", limit=candidates)
        elif mode in ("bm25", "sparse"):
            res = self.client.query_points(self.collection, query=sparse, using="bm25", limit=candidates)
        else:
            res = self.client.query_points(
                self.collection,
                prefetch=[m.Prefetch(query=dense, using="dense", limit=candidates),
                          m.Prefetch(query=sparse, using="bm25", limit=candidates)],
                query=m.FusionQuery(fusion=m.Fusion.RRF), limit=candidates)
        hits = []
        for p in res.points:
            c = self.chunks[int(p.id)]
            if flt and not flt(c):
                continue
            hits.append(Hit(c, float(p.score)))
        return hits[:k]

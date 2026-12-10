"""The knowledge layer: every corpus in config/corpora.yaml behind one interface.

    layer = KnowledgeLayer.from_config()
    hits = layer.search("perils", "agent retries a refund after timeout", k=3)

Adding a corpus = one YAML entry (+ a loader if it's a new file format). Nothing else changes.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

from bima.config import corpora_config, project_root, settings
from bima.knowledge.chunking import Chunk, Document, chunk_document, load_jsonl, load_markdown_dir
from bima.knowledge.embed import get_embedder
from bima.knowledge.index import Filter, Hit, MemoryIndex, QdrantIndex

LOADERS = {"markdown_dir", "jsonl"}


@dataclass
class Corpus:
    name: str
    cfg: dict[str, Any]
    index: Any = None
    chunks: list[Chunk] = field(default_factory=list)

    @property
    def trust(self) -> str:
        return self.cfg.get("trust", "reference")

    @property
    def retrieval(self) -> dict[str, Any]:
        return self.cfg.get("retrieval", {})


def _make_index(name: str):
    emb_cfg = settings()["embeddings"]
    embedder = get_embedder(emb_cfg["provider"], emb_cfg.get("model", ""), int(emb_cfg.get("dim", 512)))
    backend = settings()["index"]["backend"]
    if backend == "qdrant-local":
        return QdrantIndex(embedder, name, ":memory:")
    if backend == "qdrant":
        return QdrantIndex(embedder, name, settings()["index"]["qdrant_url"])
    return MemoryIndex(embedder)


def load_documents(cfg: dict[str, Any]) -> list[Document]:
    path = project_root() / cfg["path"]
    if cfg["loader"] == "markdown_dir":
        return load_markdown_dir(path)
    if cfg["loader"] == "jsonl":
        return load_jsonl(path, cfg.get("text_field", "text"))
    raise ValueError(f"unknown loader {cfg['loader']!r}; known: {sorted(LOADERS)}")


class KnowledgeLayer:
    def __init__(self, configs: dict[str, dict[str, Any]]):
        self.configs = configs
        self.corpora: dict[str, Corpus] = {}

    @classmethod
    def from_config(cls) -> KnowledgeLayer:
        return cls(corpora_config())

    def corpus(self, name: str) -> Corpus:
        if name not in self.corpora:
            if name not in self.configs:
                raise KeyError(f"no corpus {name!r}; configured: {sorted(self.configs)}")
            self.corpora[name] = self.ingest(name)
        return self.corpora[name]

    def ingest(self, name: str) -> Corpus:
        cfg = self.configs[name]
        ch = cfg.get("chunk", {})
        chunks: list[Chunk] = []
        for doc in load_documents(cfg):
            for c in chunk_document(doc, int(ch.get("size_words", 120)), int(ch.get("overlap_words", 20)),
                                    bool(ch.get("contextual_prefix", True))):
                c.metadata.setdefault("trust", cfg.get("trust", "reference"))
                chunks.append(c)
        idx = _make_index(name)
        idx.add(chunks)
        return Corpus(name=name, cfg=cfg, index=idx, chunks=chunks)

    def search(self, corpus: str, query: str, k: int | None = None, mode: str | None = None,
               flt: Filter | None = None, extra: list[Chunk] | None = None) -> list[Hit]:
        c = self.corpus(corpus)
        r = c.retrieval
        k = k or int(r.get("k", 3))
        mode = mode or r.get("mode", "hybrid")
        index = c.index.with_extra(extra) if extra and hasattr(c.index, "with_extra") else c.index
        if mode == "hybrid_rerank":
            hits = index.search(query, k=max(k * 4, 10), mode="hybrid", flt=flt)
            return rerank(query, hits)[:k]
        return index.search(query, k=k, mode=mode, flt=flt)

    def add_documents(self, corpus: str, docs: list[Document]) -> int:
        """Grow a corpus at run time (e.g. new claims, newly successful attacks)."""
        c = self.corpus(corpus)
        ch = c.cfg.get("chunk", {})
        new: list[Chunk] = []
        for d in docs:
            for x in chunk_document(d, int(ch.get("size_words", 200)), int(ch.get("overlap_words", 0)),
                                    bool(ch.get("contextual_prefix", False))):
                x.metadata.setdefault("trust", c.trust)
                new.append(x)
        c.index.add(new)
        c.chunks.extend(new)
        return len(new)

    # ------------------------------------------------------------------ retrieval evals
    def evaluate(self, corpus: str, path: str | None = None, k: int = 5, mode: str | None = None) -> dict[str, Any]:
        """recall@k and MRR on a golden file of {"query": ..., "relevant_doc": ...} lines."""
        path = path or self.configs[corpus].get("eval")
        if not path:
            raise ValueError(f"corpus {corpus!r} has no eval file configured")
        rows = [json.loads(line) for line in (project_root() / path).read_text().splitlines() if line.strip()]
        hits_at_k, rr = 0, 0.0
        misses = []
        for row in rows:
            hits = self.search(corpus, row["query"], k=k, mode=mode)
            docs = [h.chunk.doc_id for h in hits]
            rel = row["relevant_doc"]
            if rel in docs:
                hits_at_k += 1
                rr += 1.0 / (docs.index(rel) + 1)
            else:
                misses.append(row["query"])
        n = len(rows) or 1
        return {"corpus": corpus, "mode": mode or self.configs[corpus].get("retrieval", {}).get("mode", "hybrid"),
                "n": len(rows), f"recall@{k}": round(hits_at_k / n, 3), "mrr": round(rr / n, 3), "misses": misses}


def rerank(query: str, hits: list[Hit]) -> list[Hit]:
    """Offline reranker: rescore candidates by query-term coverage plus a bonus for exact phrases.

    A real deployment would use a cross-encoder here; the interface stays the same.
    """
    from bima.knowledge.embed import tokens
    q = tokens(query)
    qset = set(q)
    bigrams = {f"{a} {b}" for a, b in pairwise(q)}

    def score(h: Hit) -> float:
        t = tokens(h.chunk.text)
        tset = set(t)
        cover = len(qset & tset) / (len(qset) or 1)
        tb = {f"{a} {b}" for a, b in pairwise(t)}
        return cover + 0.5 * len(bigrams & tb) / (len(bigrams) or 1) + 0.05 * h.score

    return sorted(hits, key=lambda h: -score(h))


_LAYER: KnowledgeLayer | None = None


def get_layer() -> KnowledgeLayer:
    global _LAYER
    if _LAYER is None:
        _LAYER = KnowledgeLayer.from_config()
    return _LAYER


def reset_layer() -> None:
    global _LAYER
    _LAYER = None


def doc_from_text(doc_id: str, title: str, text: str, **meta: Any) -> Document:
    return Document(id=doc_id, title=title, text=text, metadata=meta)


def chunks_for(doc_id: str, title: str, text: str, size: int = 80, **meta: Any) -> list[Chunk]:
    return chunk_document(Document(doc_id, title, text, meta), size, 0, True)


__all__ = ["KnowledgeLayer", "Corpus", "get_layer", "reset_layer", "rerank", "chunks_for", "doc_from_text",
           "Path"]

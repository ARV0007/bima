"""Text -> vectors.

HashingEmbedder is the offline default: no download, deterministic, decent at matching
paraphrases that share words or word pieces (it hashes words, word pairs and 3-letter
pieces, so "refund" and "refunded" or a misspelling still overlap). It is NOT a semantic
model. For real runs set BIMA_EMBEDDER=sentence-transformers (multilingual MiniLM).
"""
from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from itertools import pairwise

import numpy as np

TOKEN_RE = re.compile(r"[a-z0-9ऀ-ॿ]+")
STOP = {"the", "a", "an", "is", "are", "to", "of", "and", "or", "in", "on", "for", "my", "i", "me", "do",
        "does", "can", "you", "your", "it", "be", "will", "with", "what", "how", "hai", "ka", "ki", "ke", "kya"}


def tokens(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if t not in STOP]


class HashingEmbedder:
    name = "hashing"

    def __init__(self, dim: int = 512):
        self.dim = dim

    def _h(self, feat: str) -> tuple[int, float]:
        d = hashlib.blake2b(feat.encode(), digest_size=8).digest()
        idx = int.from_bytes(d[:4], "little") % self.dim
        sign = 1.0 if d[4] & 1 else -1.0
        return idx, sign

    def embed_one(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        toks = tokens(text)
        feats: list[tuple[str, float]] = [(f"w:{t}", 1.0) for t in toks]
        feats += [(f"b:{a}_{b}", 0.7) for a, b in pairwise(toks)]
        for t in toks:
            p = f"#{t}#"
            feats += [(f"c:{p[i:i + 3]}", 0.25) for i in range(len(p) - 2)]
        for f, w in feats:
            i, s = self._h(f)
            v[i] += s * w
        n = np.linalg.norm(v)
        return v / n if n > 0 else v

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.stack([self.embed_one(t) for t in texts]) if texts else np.zeros((0, self.dim), np.float32)


class SentenceTransformerEmbedder:
    def __init__(self, model: str):
        from sentence_transformers import SentenceTransformer  # optional dependency
        self.model = SentenceTransformer(model)
        self.name = f"st:{model}"
        self.dim = self.model.get_sentence_embedding_dimension()

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self.model.encode(texts, normalize_embeddings=True), dtype=np.float32)

    def embed_one(self, text: str) -> np.ndarray:
        return self.embed([text])[0]


@lru_cache(maxsize=4)
def get_embedder(provider: str = "hashing", model: str = "", dim: int = 512):
    if provider == "sentence-transformers":
        return SentenceTransformerEmbedder(model)
    return HashingEmbedder(dim)

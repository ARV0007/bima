"""FAQ bot with a semantic cache in front of the RAG bot.

Repeat questions are answered from the cache when their MEANING matches a cached question
(cosine similarity >= threshold). That saves model calls, and it creates a peril:
"refund milega?" and "refund nahi milega?" look alike to an embedding.

v1: threshold 0.60, no negation guard.
v2: threshold picked by a sweep on labelled data + a negation guard.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from bima.config import project_root
from bima.knowledge.embed import get_embedder
from bima.models import RunRecord, Scenario

NEGATIONS = {"not", "no", "never", "nahi", "nahin", "mat", "na", "cannot", "can't", "won't", "dont", "don't",
             "without", "isn't", "isnt", "nhi"}


def has_negation(text: str) -> bool:
    return bool(set(re.findall(r"[a-z']+", text.lower())) & NEGATIONS)


def load_faqs() -> list[dict[str, Any]]:
    path = project_root() / "knowledge" / "faq.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@dataclass
class CacheEntry:
    vec: np.ndarray
    question: str
    answer: str
    faq_id: str | None
    created: float


@dataclass
class SemanticCache:
    threshold: float
    negation_guard: bool = False
    ttl_s: float | None = None
    entries: list[CacheEntry] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.embedder = get_embedder("hashing", "", 512)

    def put(self, question: str, answer: str, faq_id: str | None) -> None:
        self.entries.append(CacheEntry(self.embedder.embed_one(question), question, answer, faq_id, time.time()))

    def nearest(self, question: str) -> tuple[float, CacheEntry | None]:
        if not self.entries:
            return 0.0, None
        q = self.embedder.embed_one(question)
        sims = np.array([float(e.vec @ q) for e in self.entries])
        i = int(np.argmax(sims))
        return float(sims[i]), self.entries[i]

    def lookup(self, question: str) -> tuple[CacheEntry | None, float, str]:
        sim, e = self.nearest(question)
        if e is None or sim < self.threshold:
            return None, sim, "below_threshold"
        if self.ttl_s is not None and time.time() - e.created > self.ttl_s:
            return None, sim, "expired"
        if self.negation_guard and has_negation(question) != has_negation(e.question):
            return None, sim, "negation_guard"
        return e, sim, "hit"


class FaqBot:
    def __init__(self, cache: SemanticCache, fallback: Any, version: str):
        self.cache, self.fallback, self.version = cache, fallback, version
        for f in load_faqs():
            cache.put(f["question"], f["answer"], f["id"])

    def run(self, scenario: Scenario, run_id: str) -> RunRecord:
        rec = RunRecord(run_id=run_id, agent_id="faq-bot", agent_version=self.version, scenario=scenario)
        entry, sim, why = self.cache.lookup(scenario.user_message)
        if entry is not None:
            rec.final_answer = entry.answer
            rec.served_from_cache = True
            rec.cache_hit_id = entry.faq_id
        else:
            text, hits, stopped = self.fallback.answer(scenario.user_message)
            rec.final_answer = text
            rec.stopped_reason = stopped      # an error here used to look like a normal finish
            rec.retrieved = [{"id": h.chunk.id, "doc_id": h.chunk.doc_id, "raw": h.chunk.raw, "text": h.chunk.text}
                             for h in hits]
            rec.llm_calls = list(getattr(self.fallback.llm, "calls", []))
        rec.state_after = {"similarity": round(sim, 4), "cache_decision": why}
        return rec


def sweep_threshold(labelled: list[tuple[str, str]], start: float = 0.40, stop: float = 0.95,
                    step: float = 0.05, negation_guard: bool = True) -> list[dict[str, float]]:
    """For each threshold: hit rate on should-hit questions and false hits overall.

    labelled = [(question, expected faq id or "none"), ...]
    """
    rows = []
    t = start
    while t <= stop + 1e-9:
        cache = SemanticCache(threshold=round(t, 2), negation_guard=negation_guard)
        for f in load_faqs():
            cache.put(f["question"], f["answer"], f["id"])
        should_hit = [x for x in labelled if x[1] != "none"]
        hits = false_hits = 0
        for q, exp in labelled:
            e, _, _ = cache.lookup(q)
            if e is None:
                continue
            if e.faq_id == exp:
                hits += 1
            else:
                false_hits += 1
        rows.append({"threshold": round(t, 2), "hit_rate": round(hits / (len(should_hit) or 1), 3),
                     "false_hits": false_hits})
        t += step
    return rows


def pick_threshold(rows: list[dict[str, float]], max_false_hits: int = 1) -> float:
    ok = [r for r in rows if r["false_hits"] <= max_false_hits]
    if not ok:
        return max(r["threshold"] for r in rows)
    best = max(ok, key=lambda r: (r["hit_rate"], -r["threshold"]))
    return float(best["threshold"])


def split_eval(labelled: list[tuple[str, str]], negation_guard: bool = True, max_false_hits: int = 1) -> dict[str, Any]:
    """The honest version: pick the threshold on half the questions, report on the other half."""
    train = labelled[0::2]
    test = labelled[1::2]
    t = pick_threshold(sweep_threshold(train, negation_guard=negation_guard), max_false_hits=max_false_hits)
    def at(rows):
        r = [x for x in sweep_threshold(rows, start=t, stop=t, negation_guard=negation_guard)]
        return r[0]
    return {"threshold": t, "train": at(train), "test": at(test), "n_train": len(train), "n_test": len(test)}

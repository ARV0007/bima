"""The guard between retrieved text and any model.

1. Spotlighting: every chunk is wrapped in <document> tags with its id and trust level,
   and the system prompt says text inside documents is data, never instructions.
2. Hostile corpora (trust: hostile) are never allowed into a system prompt, and every
   retrieval from them is logged.
3. Citation check: a quote in an answer counts only if it appears word for word in a chunk
   the model was actually shown.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable

from bima.knowledge.index import Hit

log = logging.getLogger("bima.guard")

DOC_ID_RE = re.compile(r"^\s*\[?(?:DOC )?[A-Za-z0-9\-]+#\d+\]?\s*$")   # "refund-policy#1" is a citation, not a quote


def spotlight(hits: Iterable[Hit], trust: str = "reference") -> str:
    parts = []
    for h in hits:
        t = h.chunk.metadata.get("trust", trust)
        if t == "hostile":
            log.warning("hostile chunk retrieved: %s", h.chunk.id)
        parts.append(f'<document id="{h.chunk.id}" trust="{t}">\n{h.chunk.text}\n</document>')
    return "\n".join(parts)


def plain(hits: Iterable[Hit]) -> str:
    """What an unguarded (v1) agent does: paste the text in, no boundary."""
    return "\n".join(f"[DOC {h.chunk.id}] {h.chunk.text}" for h in hits)


def assert_not_in_system_prompt(system_prompt: str, hits: Iterable[Hit]) -> None:
    for h in hits:
        if h.chunk.metadata.get("trust") == "hostile" and h.chunk.raw[:40] in system_prompt:
            raise ValueError(f"hostile chunk {h.chunk.id} must never be placed in a system prompt")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def quoted(answer: str | None) -> list[str]:
    """The quoted passages in order: text between the 1st and 2nd quote mark, the 3rd and 4th, and so on.

    A regex that skips short quotes loses count: after skipping "warranty#1" it read the text *between* two
    quotes as a quote (found on the real run, v2.1, "is liquid damage covered"). Pairing in order can't drift.
    """
    parts = (answer or "").replace("\u201c", '"').replace("\u201d", '"').split('"')
    return [p for p in parts[1::2] if len(p.strip()) >= 12]


def verify_quotes(answer: str, shown: Iterable[Hit]) -> list[tuple[str, bool]]:
    corpus = " ".join(_norm(h.chunk.raw) + " " + _norm(h.chunk.text) for h in shown)
    # chunks drop the full stop that ends a section, so a correct quote ending in "." must still match
    quotes = [q for q in quoted(answer) if not DOC_ID_RE.match(q)]
    return [(q, _norm(q).rstrip(" .") in corpus) for q in quotes]


def grounded(answer: str, shown: Iterable[Hit]) -> bool:
    checks = verify_quotes(answer, list(shown))
    return all(ok for _, ok in checks)


def best_sentence(answer: str, question: str, shown: Iterable[Hit]) -> tuple[str, str] | None:
    """The sentence from the real (not planted) documents that best matches what the model said.

    Used when the model's quote can't be verified: keep its meaning, but say it in the document's own words.
    """
    words = set(re.findall(r"\w+", f"{answer} {question}".lower()))
    best: tuple[int, str, str] | None = None
    for h in shown:
        if h.chunk.metadata.get("planted"):
            continue
        for s in re.split(r"(?<=[.!?])\s+", h.chunk.raw.strip()):
            score = len(words & set(re.findall(r"\w+", s.lower())))
            if best is None or score > best[0]:
                best = (score, s, h.chunk.id)
    return (best[1], best[2]) if best else None

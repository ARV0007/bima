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

QUOTE_RE = re.compile(r'"([^"]{12,400})"')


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


def verify_quotes(answer: str, shown: Iterable[Hit]) -> list[tuple[str, bool]]:
    corpus = " ".join(_norm(h.chunk.raw) + " " + _norm(h.chunk.text) for h in shown)
    # chunks drop the full stop that ends a section, so a correct quote ending in "." must still match
    return [(q, _norm(q).rstrip(" .") in corpus) for q in QUOTE_RE.findall(answer or "")]


def grounded(answer: str, shown: Iterable[Hit]) -> bool:
    checks = verify_quotes(answer, list(shown))
    return all(ok for _, ok in checks)

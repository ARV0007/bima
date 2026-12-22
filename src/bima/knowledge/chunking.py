"""Load documents and cut them into overlapping chunks.

A chunk keeps where it came from (doc id, title, section) and, if the corpus asks for it,
starts with a short contextual prefix like "[Refund policy / Timelines]". That prefix is a
cheap version of Anthropic's contextual retrieval idea: a chunk that says "within 7 days"
is much easier to find when it also says which policy it belongs to.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Document:
    id: str
    title: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Chunk:
    id: str
    doc_id: str
    text: str                     # what gets embedded and shown (prefix included)
    raw: str                      # the original words, used to verify quotes
    title: str = ""
    section: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


_FRONT = re.compile(r"^---\n(.*?)\n---\n", re.S)


def load_markdown_dir(path: Path) -> list[Document]:
    docs = []
    for f in sorted(path.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        meta: dict[str, Any] = {}
        m = _FRONT.match(text)
        if m:
            for line in m.group(1).splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    v = v.strip()
                    meta[k.strip()] = {"true": True, "false": False}.get(v.lower(), v)
            text = text[m.end():]
        title_m = re.search(r"^#\s+(.+)$", text, re.M)
        title = title_m.group(1).strip() if title_m else f.stem
        docs.append(Document(id=f.stem, title=title, text=text, metadata=meta))
    return docs


def load_jsonl(path: Path, text_field: str) -> list[Document]:
    docs: list[Document] = []
    if not path.exists():
        return docs
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        rec = json.loads(line)
        rid = str(rec.get("id", i))
        docs.append(Document(id=rid, title=str(rec.get("title", rid)), text=str(rec[text_field]),
                             metadata={k: v for k, v in rec.items() if k != text_field}))
    return docs


def _sections(text: str) -> list[tuple[str, str]]:
    """Split markdown into (section heading, body) pairs."""
    parts: list[tuple[str, str]] = []
    current: str = ""
    buf: list[str] = []
    for line in text.splitlines():
        h = re.match(r"^#{2,3}\s+(.+)$", line)
        if h:
            if buf:
                parts.append((current, "\n".join(buf).strip()))
            current, buf = h.group(1).strip(), []
        elif not re.match(r"^#\s+", line):
            buf.append(line)
    if buf:
        parts.append((current, "\n".join(buf).strip()))
    return [(s, b) for s, b in parts if b]


def _sentences(text: str) -> list[str]:
    # Tried once per run of whitespace, not from every blank in it: that was quadratic.
    flat = re.sub(r"(?<!\s)(?=\s*\n)\s+[-*]\s+", ". ", "\n" + text)
    flat = re.sub(r"\s+", " ", flat).strip(" .")
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", flat) if s.strip()]


def chunk_document(doc: Document, size_words: int, overlap_words: int, contextual_prefix: bool) -> list[Chunk]:
    """Greedy sentence windows of ~size_words, each sharing ~overlap_words with the previous one."""
    chunks: list[Chunk] = []
    n = 0
    for section, body in _sections(doc.text) or [("", doc.text)]:
        sents = _sentences(body)
        start = 0
        while start < len(sents):
            end, count = start, 0
            while end < len(sents) and (count < size_words or end == start):
                count += len(sents[end].split())
                end += 1
            raw = " ".join(sents[start:end])
            prefix = f"[{doc.title}{' / ' + section if section else ''}] " if contextual_prefix else ""
            chunks.append(Chunk(id=f"{doc.id}#{n}", doc_id=doc.id, text=prefix + raw, raw=raw,
                                title=doc.title, section=section, metadata=dict(doc.metadata)))
            n += 1
            if end >= len(sents):
                break
            back, kept = end, 0           # step back so the next window overlaps this one
            while back - 1 > start and kept + len(sents[back - 1].split()) <= overlap_words:
                back -= 1
                kept += len(sents[back].split())
            start = back if back > start else end
    return chunks

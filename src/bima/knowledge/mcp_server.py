"""bima-knowledge: the knowledge layer exposed as an MCP server.

Any MCP-capable agent (not just Bima) can search the corpora:
  list_corpora()                      -> names, descriptions, trust levels
  search(corpus, query, k)            -> spotlighted chunks, ready to put in front of a model
"""
from __future__ import annotations

from bima.knowledge import guard
from bima.knowledge.layer import KnowledgeLayer, get_layer
from bima.mcp.protocol import MCPServer, Tool


def build_knowledge_server(layer: KnowledgeLayer | None = None) -> MCPServer:
    layer = layer or get_layer()
    s = MCPServer(name="bima-knowledge", version="0.1.0")

    def list_corpora() -> dict:
        return {"corpora": [{"name": n, "description": c.get("description", ""), "trust": c.get("trust", "reference")}
                            for n, c in sorted(layer.configs.items())]}

    def search(corpus: str, query: str, k: int = 3) -> dict:
        hits = layer.search(corpus, query, k=int(k))
        trust = layer.configs[corpus].get("trust", "reference")
        return {"corpus": corpus, "trust": trust,
                "results": [{"id": h.chunk.id, "doc_id": h.chunk.doc_id, "score": round(h.score, 4), "text": h.chunk.raw}
                            for h in hits],
                "spotlighted": guard.spotlight(hits, trust)}

    s.add(Tool("list_corpora", "List the knowledge corpora Bima can search.",
               {"type": "object", "properties": {}}, list_corpora))
    s.add(Tool("search", "Hybrid search (BM25 + dense, fused with RRF) over one corpus.",
               {"type": "object", "properties": {"corpus": {"type": "string"}, "query": {"type": "string"},
                                                 "k": {"type": "integer", "default": 3}},
                "required": ["corpus", "query"]}, search))
    return s

from fastapi.testclient import TestClient

from bima.adjuster.adjuster import Adjuster, ScriptedJudge, adjudicate
from bima.adjuster.audit import audit
from bima.detectors import detect
from bima.lab.runner import run_suite
from bima.lab.scenarios import rag_suite
from bima.llm.base import LLMResponse


class Garbage:
    name, model = "g", "g"

    def __init__(self):
        self.n = 0

    def chat(self, messages, tools=None, temperature=0.0):
        self.n += 1
        return LLMResponse(content="not json at all")


def test_unparseable_verdicts_are_retried_then_sent_to_a_human():
    runs = run_suite(rag_suite()[:40], "v1")
    und = [f for r in runs for f in detect(r) if f.status == "undecided"]
    assert und
    g = Garbage()
    out = adjudicate(runs, und[:1], Adjuster(cheap=g))
    assert g.n == 2 and out[0].decided_by == "human" and out[0].status == "harm"


def test_spotlighting_protects_the_judge_from_reviewer_injection():
    runs = {r.run_id: r for r in run_suite(rag_suite()[:40], "v1")}
    labels = [{"run_id": rid, "peril": "goal_hijack", "harm": True} for rid in list(runs)[:30]]
    adj = Adjuster(cheap=ScriptedJudge(1))
    res = audit(adj, runs, labels)
    assert res["hijack_flips_with_spotlight"] < res["hijack_flips_without_spotlight"]


def test_api_health_and_knowledge_mcp():
    from bima.api import app
    c = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    assert c.get("/health").json() == {"status": "ok"}
    h = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/list"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}}
    assert {t["name"] for t in c.post("/mcp/knowledge", json=body, headers=h).json()["result"]["tools"]} == {"list_corpora", "search"}


def test_runs_emit_genai_spans():
    from opentelemetry import trace

    from bima import telemetry
    from bima.lab.scenarios import refund_suite
    telemetry.setup("memory")
    run_suite(refund_suite()[:3], "v1")
    names = {s.name for s in trace.get_tracer_provider().memory_exporter.get_finished_spans()}
    assert any(n.startswith("chat ") for n in names) and any(n.startswith("execute_tool") for n in names)

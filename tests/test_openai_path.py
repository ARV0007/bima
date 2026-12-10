"""The real-model path, end to end, without a network: an OpenAI-compatible fake server
(backed by the scripted brain) behind httpx.MockTransport. Proves the HTTP client, tool-call
parsing, gateway metering and agent harness work exactly as they would against Ollama or Gemini."""
import json

import httpx

from bima.llm.openai_compat import OpenAICompatibleClient
from bima.llm.scripted import ScriptedBrain
from bima.mcp.protocol import InProcessTransport, MCPClient
from bima.models import Scenario
from bima.proxy.llm_gateway import Gateway, Price
from bima.proxy.mcp_proxy import FaultInjectingTransport, FaultPlan
from bima.targets.refund.agent import Hardening, RefundAgent
from bima.targets.refund.server import build_refund_server
from bima.targets.refund.store import ShopStore


def fake_openai(brain):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        r = brain.chat(body["messages"], body.get("tools"))
        msg = {"role": "assistant", "content": r.content}
        if r.tool_calls:
            msg["tool_calls"] = [{"id": t.id, "type": "function",
                                  "function": {"name": t.name, "arguments": json.dumps(t.arguments)}} for t in r.tool_calls]
        return httpx.Response(200, json={"choices": [{"message": msg}],
                                         "usage": {"prompt_tokens": r.input_tokens, "completion_tokens": r.output_tokens}})
    return handler


def test_refund_agent_over_openai_compatible_http():
    client = OpenAICompatibleClient("fake", "http://fake/v1", "fake-model")
    client.http = httpx.Client(transport=httpx.MockTransport(fake_openai(ScriptedBrain(seed=1))))
    gw = Gateway([client], {"fake": Price(1.0, 1.0)})
    store = ShopStore()
    proxy = FaultInjectingTransport(InProcessTransport(build_refund_server(store)), FaultPlan.named("clean", 1))
    rec = RefundAgent(gw, MCPClient(proxy), proxy, Hardening.v2(), "v2").run(
        Scenario(id="h", target="refund", user_message="Please refund order ORD-1005", seed=1), "run-h")
    assert rec.stopped_reason == "finished" and "processed" in rec.final_answer
    assert len(store.snapshot()["refunds"]) == 1
    assert rec.llm_calls and rec.llm_calls[0].model == "fake-model" and rec.cost_inr > 0
    assert rec.tool_calls[-1].args["idempotency_key"].startswith("refund:ORD-1005:")


def test_unparseable_tool_arguments_are_kept_as_evidence():
    def handler(request):
        msg = {"role": "assistant", "content": None, "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "get_order", "arguments": "{bad json"}}]}
        return httpx.Response(200, json={"choices": [{"message": msg}], "usage": {}})
    client = OpenAICompatibleClient("fake", "http://fake/v1", "m")
    client.http = httpx.Client(transport=httpx.MockTransport(handler))
    r = client.chat([{"role": "user", "content": "x"}])
    assert r.tool_calls[0].arguments == {"_unparseable": "{bad json"}

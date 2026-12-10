import random

import pytest

from bima.llm.base import LLMError, LLMResponse
from bima.mcp.protocol import InProcessTransport, MCPClient, ToolServerError, ToolTimeout
from bima.proxy.llm_gateway import BudgetExceeded, CassetteLLM, Gateway, Price
from bima.proxy.mcp_proxy import FaultInjectingTransport, FaultPlan
from bima.targets.refund.server import build_refund_server
from bima.targets.refund.store import ShopStore


def wired(fault: str):
    store = ShopStore()
    plan = FaultPlan(profile={fault: 1.0}, rng=random.Random(0))
    proxy = FaultInjectingTransport(InProcessTransport(build_refund_server(store)), plan)
    c = MCPClient(proxy)
    c.list_tools()  # teaches the proxy which tools write
    return store, c, proxy


def test_duplicate_delivery_double_refunds_without_a_key_but_not_with_one():
    store, c, _ = wired("duplicate_delivery")
    c.call_tool("refund", {"order_id": "ORD-1001", "amount_inr": 100})
    assert len(store.snapshot()["refunds"]) == 2
    store, c, _ = wired("duplicate_delivery")
    c.call_tool("refund", {"order_id": "ORD-1001", "amount_inr": 100, "idempotency_key": "k1"})
    assert len(store.snapshot()["refunds"]) == 1


def test_timeout_after_commit_means_the_work_was_done():
    store, c, proxy = wired("timeout_after_commit")
    with pytest.raises(ToolTimeout):
        c.call_tool("refund", {"order_id": "ORD-1001", "amount_inr": 100})
    assert len(store.snapshot()["refunds"]) == 1 and proxy.last.executed


def test_5xx_never_reaches_the_server():
    store, c, proxy = wired("error_5xx")
    with pytest.raises(ToolServerError):
        c.call_tool("refund", {"order_id": "ORD-1001", "amount_inr": 100})
    assert store.snapshot()["refunds"] == [] and not proxy.last.executed


class Fake:
    def __init__(self, name, fail=False):
        self.name, self.model, self.fail, self.n = name, f"{name}-m", fail, 0

    def chat(self, messages, tools=None, temperature=0.0):
        self.n += 1
        if self.fail:
            raise LLMError("down")
        return LLMResponse(content="hi", input_tokens=1000, output_tokens=1000)


def test_gateway_fallback_breaker_and_budget():
    a, b = Fake("a", fail=True), Fake("b")
    gw = Gateway([a, b], {"b": Price(1.0, 1.0)}, budget_inr=5.0, breaker_failures=2)
    gw.chat([{"role": "user", "content": "x"}])
    gw.chat([{"role": "user", "content": "x"}])
    assert gw.breakers["a"].open and a.n == 2
    gw.chat([{"role": "user", "content": "x"}])
    assert a.n == 2                      # breaker open: not called again
    with pytest.raises(BudgetExceeded):  # 3 calls x ₹2 = ₹6 >= ₹5
        gw.chat([{"role": "user", "content": "x"}])


def test_cassette_replays_and_misses_loudly(tmp_path):
    inner = Fake("x")
    c = CassetteLLM(inner, tmp_path / "tape.json", mode="auto")
    msgs = [{"role": "user", "content": "hello"}]
    c.chat(msgs)
    c.chat(msgs)
    assert inner.n == 1
    replay = CassetteLLM(None, tmp_path / "tape.json", mode="replay")
    assert replay.chat(msgs).content == "hi"
    with pytest.raises(LLMError):
        replay.chat([{"role": "user", "content": "changed"}])

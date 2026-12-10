import pytest

from bima.mcp.protocol import (
    ERR_HEADER_MISMATCH,
    ERR_UNSUPPORTED_VERSION,
    PROTOCOL_VERSION,
    InProcessTransport,
    MCPClient,
    ToolServerError,
)
from bima.targets.refund.server import build_refund_server
from bima.targets.refund.store import ShopStore


def client():
    return MCPClient(InProcessTransport(build_refund_server(ShopStore())))


def test_discover_and_list_are_stateless_and_ordered():
    c = client()
    d = c.discover()
    assert PROTOCOL_VERSION in d["supportedVersions"] and d["resultType"] == "complete"
    names = [t["name"] for t in c.list_tools()]
    assert names == sorted(names)
    refund = next(t for t in c.list_tools() if t["name"] == "refund")
    assert refund["annotations"]["readOnlyHint"] is False


def test_call_tool_returns_structured_content():
    out = client().call_tool("get_order", {"order_id": "ORD-1001"})
    assert out["found"] and out["id"] == "ORD-1001"


def test_version_and_header_mismatch_are_rejected():
    srv = build_refund_server(ShopStore())
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2025-11-25"}}}
    assert srv.handle(body, {})["error"]["code"] == ERR_UNSUPPORTED_VERSION
    body["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] = PROTOCOL_VERSION
    resp = srv.handle(body, {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": "tools/call"})
    assert resp["error"]["code"] == ERR_HEADER_MISMATCH


def test_tool_failure_is_a_result_not_a_protocol_error():
    with pytest.raises(ToolServerError, match="not found"):
        client().call_tool("refund", {"order_id": "ORD-9999", "amount_inr": 10})

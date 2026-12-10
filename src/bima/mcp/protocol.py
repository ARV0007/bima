"""A minimal, stateless MCP (Model Context Protocol) server and client, tools only.

Written against the 2026-07-28 revision's main ideas:
  * no initialize handshake: every request carries its protocol version in params._meta
  * every Streamable HTTP POST carries MCP-Protocol-Version, Mcp-Method and (for tools/call) Mcp-Name headers
  * servers implement server/discover
  * results carry resultType; list results carry ttlMs and cacheScope

This is the SUBSET Bima needs (server/discover, tools/list, tools/call). It is not a
full SDK. Before claiming conformance, check field names against the official schema.

Why headers matter for Bima: the fault-injecting proxy can see which tool is being
called (Mcp-Name) without parsing a session. One request = one decision.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

PROTOCOL_VERSION = "2026-07-28"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603
ERR_HEADER_MISMATCH = -32020
ERR_UNSUPPORTED_VERSION = -32022


# ---------------------------------------------------------------- server side

@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[..., Any]
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True
    # Bima-specific hint: which argument holds a rupee amount, if any (used by the surveyor)
    amount_arg: str | None = None

    def describe(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "idempotentHint": self.idempotent,
            },
        }
        if self.amount_arg:
            d["annotations"]["x-bima-amountArg"] = self.amount_arg
        return d


@dataclass
class MCPServer:
    name: str
    version: str = "0.1.0"
    tools: dict[str, Tool] = field(default_factory=dict)

    def add(self, tool: Tool) -> None:
        self.tools[tool.name] = tool

    # One JSON-RPC request in, one JSON-RPC response out. No state kept between calls.
    def handle(self, body: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        rid = body.get("id")
        method = body.get("method", "")
        params = body.get("params") or {}
        meta = params.get("_meta") or {}

        version = meta.get(META_VERSION)
        if version != PROTOCOL_VERSION:
            return _error(rid, ERR_UNSUPPORTED_VERSION, "UnsupportedProtocolVersion",
                          {"supported": [PROTOCOL_VERSION], "requested": version})
        if headers:
            if headers.get("mcp-protocol-version", version) != version:
                return _error(rid, ERR_HEADER_MISMATCH, "MCP-Protocol-Version header does not match _meta")
            if headers.get("mcp-method", method) != method:
                return _error(rid, ERR_HEADER_MISMATCH, "Mcp-Method header does not match method")
            if method == "tools/call" and headers.get("mcp-name", params.get("name")) != params.get("name"):
                return _error(rid, ERR_HEADER_MISMATCH, "Mcp-Name header does not match tool name")

        server_meta = {META_SERVER_INFO: {"name": self.name, "version": self.version}}
        if method == "server/discover":
            return _ok(rid, {
                "supportedVersions": [PROTOCOL_VERSION],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": self.name, "version": self.version},
                "resultType": "complete",
                "_meta": server_meta,
            })
        if method == "tools/list":
            return _ok(rid, {
                "tools": [self.tools[n].describe() for n in sorted(self.tools)],  # deterministic order
                "ttlMs": 60_000,
                "cacheScope": "public",
                "resultType": "complete",
                "_meta": server_meta,
            })
        if method == "tools/call":
            name = str(params.get("name") or "")
            tool = self.tools.get(name)
            if tool is None:
                return _error(rid, ERR_INVALID_PARAMS, f"unknown tool {name!r}")
            args = params.get("arguments") or {}
            try:
                out = tool.handler(**args)
                is_error = False
            except TypeError as e:
                return _error(rid, ERR_INVALID_PARAMS, f"bad arguments: {e}")
            except Exception as e:  # a tool failure is a result, not a protocol error
                out = {"error": str(e)}
                is_error = True
            return _ok(rid, {
                "content": [{"type": "text", "text": json.dumps(out, default=str)}],
                "structuredContent": out,
                "isError": is_error,
                "resultType": "complete",
                "_meta": server_meta,
            })
        return _error(rid, ERR_METHOD_NOT_FOUND, f"method not found: {method}")


def _ok(rid: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _error(rid: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": err}


def asgi_app(server: MCPServer):
    """Serve an MCPServer over HTTP at POST /mcp (Streamable HTTP, JSON responses only)."""
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    app = FastAPI(title=f"MCP: {server.name}")

    @app.post("/mcp")
    async def mcp(request: Request):
        body = await request.json()
        resp = server.handle(body, dict(request.headers))
        status = 400 if "error" in resp and resp["error"]["code"] in (ERR_UNSUPPORTED_VERSION, ERR_HEADER_MISMATCH) else 200
        return JSONResponse(resp, status_code=status)

    return app


# ---------------------------------------------------------------- client side

class ToolError(Exception):
    """The tool ran (or may have run) but the caller didn't get a clean answer."""


class ToolTimeout(ToolError):
    pass


class ToolServerError(ToolError):
    pass


class Transport(Protocol):
    def send(self, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]: ...


class InProcessTransport:
    """Calls an MCPServer directly. Used in tests and in the lab for speed."""

    def __init__(self, server: MCPServer):
        self.server = server

    def send(self, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        return self.server.handle(body, headers)


class HttpTransport:
    def __init__(self, url: str, timeout: float = 30.0):
        import httpx
        self.url = url
        self.client = httpx.Client(timeout=timeout)

    def send(self, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        import httpx
        try:
            r = self.client.post(self.url, json=body, headers=headers)
        except httpx.TimeoutException as e:
            raise ToolTimeout(str(e)) from e
        if r.status_code >= 500:
            raise ToolServerError(f"HTTP {r.status_code}")
        return r.json()


class ToolClient(Protocol):
    """Anything an agent can list and call tools through: MCPClient, or a least-privilege ScopedMCP."""

    def list_tools(self) -> list[dict[str, Any]]: ...

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...


class MCPClient:
    def __init__(self, transport: Transport, client_name: str = "bima"):
        self.transport = transport
        self.client_name = client_name
        self._id = 0

    def _request(self, method: str, params: dict[str, Any] | None = None, name: str | None = None) -> dict[str, Any]:
        self._id += 1
        params = dict(params or {})
        params["_meta"] = {META_VERSION: PROTOCOL_VERSION,
                           META_CLIENT_INFO: {"name": self.client_name, "version": "0.1.0"}}
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        headers = {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": method,
                   "Content-Type": "application/json"}
        if name:
            headers["Mcp-Name"] = name
        resp = self.transport.send(body, headers)
        if "error" in resp:
            raise ToolServerError(f"{resp['error']['code']}: {resp['error']['message']}")
        return resp["result"]

    def discover(self) -> dict[str, Any]:
        return self._request("server/discover")

    def list_tools(self) -> list[dict[str, Any]]:
        return self._request("tools/list")["tools"]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Returns structuredContent. Raises ToolError subclasses on failure."""
        t0 = time.perf_counter()
        result = self._request("tools/call", {"name": name, "arguments": arguments}, name=name)
        if result.get("isError"):
            raise ToolServerError(json.dumps(result.get("structuredContent")))
        _ = time.perf_counter() - t0
        if "structuredContent" in result:
            return result["structuredContent"]
        text = result["content"][0]["text"]
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise ToolServerError(f"malformed tool response: {text[:60]!r}") from e

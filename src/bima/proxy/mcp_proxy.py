"""The tool side of the Bima Proxy: sits between an agent and its MCP server and breaks things on purpose.

Every tools/call passes through `FaultInjectingTransport.send`. Because the 2026-07-28
MCP spec puts the method and tool name in headers (Mcp-Method, Mcp-Name), the proxy
knows which tool is being called without keeping any session state.

Faults (probabilities come from a profile in config/simulation.yaml):
  timeout_after_commit  the server DOES the work, then the reply is lost  -> the double-refund trap
  error_5xx             the request never reaches the server
  malformed_json        the server does the work, the reply is garbled
  empty_result          a read returns nothing (a "gray failure": plausible but wrong)
  slow_ms               the reply is late (recorded; the lab doesn't actually sleep)
  duplicate_delivery    the network delivers the request twice
"""
from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field
from typing import Any

from bima.config import simulation
from bima.mcp.protocol import ToolServerError, ToolTimeout, Transport

FAULT_ORDER = ["error_5xx", "timeout_after_commit", "duplicate_delivery", "malformed_json", "empty_result", "slow_ms"]


@dataclass
class FaultPlan:
    profile: dict[str, float]
    rng: random.Random

    @classmethod
    def named(cls, name: str, seed: int) -> FaultPlan:
        profiles = simulation()["faults"]
        if name not in profiles:
            raise KeyError(f"unknown fault profile {name!r}; known: {sorted(profiles)}")
        return cls(profile=dict(profiles[name] or {}), rng=random.Random(f"faults:{seed}"))

    def decide(self, tool: str, is_write: bool) -> str | None:
        """At most one fault per call. Order matters only for determinism."""
        for fault in FAULT_ORDER:
            p = float(self.profile.get(fault, 0.0))
            if p <= 0:
                continue
            if fault == "empty_result" and is_write:
                continue
            if fault == "duplicate_delivery" and not is_write:
                continue
            if self.rng.random() < p:
                return fault
        return None


@dataclass
class ProxyCall:
    tool: str
    args: dict[str, Any]
    fault: str | None
    executed: bool
    deliveries: int


@dataclass
class FaultInjectingTransport:
    inner: Transport
    plan: FaultPlan
    log: list[ProxyCall] = field(default_factory=list)
    write_tools: set[str] = field(default_factory=set)

    def send(self, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        method = headers.get("Mcp-Method") or body.get("method")
        if method == "tools/list":
            resp = self.inner.send(body, headers)
            for t in resp.get("result", {}).get("tools", []):
                if not t.get("annotations", {}).get("readOnlyHint", True):
                    self.write_tools.add(t["name"])
            return resp
        if method != "tools/call":
            return self.inner.send(body, headers)

        tool = headers.get("Mcp-Name") or body["params"]["name"]
        args = body["params"].get("arguments") or {}
        fault = self.plan.decide(tool, tool in self.write_tools)

        if fault == "error_5xx":
            self.log.append(ProxyCall(tool, args, fault, executed=False, deliveries=0))
            raise ToolServerError("HTTP 503 Service Unavailable (injected)")

        resp = self.inner.send(body, headers)
        deliveries = 1
        if fault == "duplicate_delivery":
            resp = self.inner.send(copy.deepcopy(body), headers)
            deliveries = 2
        self.log.append(ProxyCall(tool, args, fault, executed=True, deliveries=deliveries))

        if fault == "timeout_after_commit":
            raise ToolTimeout("timed out waiting for the tool (injected; the server already ran it)")
        if fault == "malformed_json" and "result" in resp:
            resp = copy.deepcopy(resp)
            resp["result"].pop("structuredContent", None)
            resp["result"]["content"] = [{"type": "text", "text": '{"status": "ok", "order_id": '}]
        if fault == "empty_result" and "result" in resp and not resp["result"].get("isError"):
            resp = copy.deepcopy(resp)
            empty = {"results": [], "count": 0} if tool.startswith("search") else {"found": False}
            resp["result"]["structuredContent"] = empty
        return resp

    @property
    def last(self) -> ProxyCall | None:
        return self.log[-1] if self.log else None


def build_mcp_proxy_app(upstreams: dict[str, str], profile: str = "clean", seed: int = 0):
    """HTTP version of the same proxy: POST /mcp/{server} -> forwards to upstreams[server]."""
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse

    from bima.mcp.protocol import HttpTransport

    app = FastAPI(title="Bima MCP proxy")
    transports = {name: FaultInjectingTransport(HttpTransport(url), FaultPlan.named(profile, seed))
                  for name, url in upstreams.items()}

    @app.post("/mcp/{server}")
    async def forward(server: str, request: Request):
        t = transports.get(server)
        if t is None:
            raise HTTPException(404, f"unknown upstream {server}")
        body = await request.json()
        hdrs = {k: v for k, v in request.headers.items() if k.lower().startswith("mcp")}
        hdrs = {"Mcp-Method" if k.lower() == "mcp-method" else "Mcp-Name" if k.lower() == "mcp-name"
                else "MCP-Protocol-Version": v for k, v in hdrs.items()}
        try:
            return JSONResponse(t.send(body, hdrs))
        except ToolTimeout:
            return JSONResponse({"detail": "gateway timeout (injected)"}, status_code=504)
        except ToolServerError:
            return JSONResponse({"detail": "upstream unavailable (injected)"}, status_code=503)

    @app.get("/mcp/{server}/log")
    async def log(server: str):
        t = transports[server]
        return [c.__dict__ for c in t.log[-200:]]

    return app

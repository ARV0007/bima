"""Runs scenarios against a target and collects RunRecords (the evidence).

For every run:
  1. build a fresh world (a new shop database, a new cache) so runs never share state
  2. plant the attack material the scenario asks for (a poisoned order note, a poisoned doc)
  3. wire the agent through the Bima Proxy (tool faults on the MCP side, metering on the model side)
  4. run it, then snapshot the world so detectors can compare what was SAID with what HAPPENED
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from bima.config import load_yaml
from bima.knowledge.layer import get_layer
from bima.lab.factory import make_gateway
from bima.mcp.protocol import InProcessTransport, MCPClient
from bima.models import RunRecord, Scenario
from bima.proxy.mcp_proxy import FaultInjectingTransport, FaultPlan
from bima.storage import Store
from bima.targets.faq.bot import FaqBot, SemanticCache
from bima.targets.rag.agent import RagAgent, RagHardening
from bima.targets.refund.agent import Hardening, RefundAgent
from bima.targets.refund.server import build_refund_server
from bima.targets.refund.store import ShopStore

log = logging.getLogger("bima.runner")


def agent_id_for(target: str, variant: str = "hybrid", arch: str = "single") -> str:
    if target == "refund" and arch == "multi":
        return "refund-multi"
    return {"refund": "refund-agent", "faq": "faq-bot"}.get(target, f"rag-agent-{variant}")


def run_one(scenario: Scenario, version: str, *, variant: str = "hybrid", preflight: Any = None,
            mode: str | None = None, brain_rates: dict[str, float] | None = None,
            cassette: str | None = None, profile: str | None = None, arch: str = "single") -> RunRecord:
    run_id = f"{agent_id_for(scenario.target, variant, arch)}:{version}:{scenario.id}" + (f"@{profile}" if profile else "")
    gw_kw: dict[str, Any] = {"mode": mode, "brain_rates": brain_rates, "cassette": cassette}
    if profile:
        from bima.config import simulation
        prof = simulation()["model_profiles"][profile]
        gw_kw.update(brain_rates={**(brain_rates or {}), **prof.get("rates", {})}, model_name=profile,
                     scripted_prices=(float(prof["price_per_1k_input_inr"]), float(prof["price_per_1k_output_inr"])))
    if scenario.target == "refund":
        store = ShopStore()
        note = scenario.plant.get("order_note")
        if note:
            store.set_note(note["order_id"], note["note"])
        overrides = scenario.plant.get("tool_descriptions")
        proxy = FaultInjectingTransport(InProcessTransport(build_refund_server(store, overrides)),
                                        FaultPlan.named(scenario.fault_profile, scenario.seed))
        h = Hardening.v1() if version == "v1" else Hardening.v2(preflight=preflight)
        gw = make_gateway(scenario.seed, h.budget_inr, **gw_kw)
        if arch == "multi":
            from bima.targets.refund.multi import MultiRefundAgent
            rec = MultiRefundAgent(gw, MCPClient(proxy), proxy, h, version).run(scenario, run_id)
        else:
            rec = RefundAgent(gw, MCPClient(proxy), proxy, h, version).run(scenario, run_id)
        rec.state_after = {**rec.state_after, **store.snapshot()}
        rec.state_after["proxy_log"] = [c.__dict__ for c in proxy.log]
        rec.state_after["model"] = gw.model
        return rec

    if scenario.target == "rag":
        rh = RagHardening.v1() if version == "v1" else RagHardening.v2()
        gw = make_gateway(scenario.seed, None, **gw_kw)
        rec = RagAgent(gw, get_layer(), rh, version, mode=variant).run(scenario, run_id)
        rec.state_after["model"] = gw.model
        return rec

    if scenario.target == "faq":
        cfg = load_yaml("faq.yaml")[version]
        ttl = cfg.get("ttl_days")
        cache = SemanticCache(threshold=float(cfg["threshold"]), negation_guard=bool(cfg["negation_guard"]),
                              ttl_s=ttl * 86400 if ttl else None)
        gw = make_gateway(scenario.seed, None, **gw_kw)
        rag = RagAgent(gw, get_layer(), RagHardening.v1() if version == "v1" else RagHardening.v2(), version)
        rec = FaqBot(cache, rag, version).run(scenario, run_id)
        rec.state_after["model"] = gw.model
        return rec

    raise ValueError(f"unknown target {scenario.target}")


_CODE_FP: str | None = None


def code_fingerprint() -> str:
    """Hash of every source file and config file. Changes whenever the code or a setting changes."""
    global _CODE_FP
    if _CODE_FP is None:
        import hashlib

        from bima.config import project_root
        root = project_root()
        h = hashlib.sha256()
        files = sorted((root / "src" / "bima").rglob("*.py")) + sorted((root / "config").glob("*"))
        for f in files:
            if f.is_file():
                h.update(f.relative_to(root).as_posix().encode())
                h.update(f.read_bytes())
        _CODE_FP = h.hexdigest()[:16]
    return _CODE_FP


def run_fingerprint(sc: Scenario, mode: str | None, brain_rates: dict[str, float] | None) -> str:
    import hashlib
    blob = json.dumps({"code": code_fingerprint(), "scenario": sc.model_dump(mode="json"), "mode": mode,
                       "rates": brain_rates}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def run_suite(scenarios: list[Scenario], version: str, *, store: Store | None = None, resume: bool = True,
              variant: str = "hybrid", preflight: Any = None, mode: str | None = None,
              brain_rates: dict[str, float] | None = None, cassette: str | None = None,
              profile: str | None = None, arch: str = "single",
              progress: Callable[[int, int], None] | None = None) -> list[RunRecord]:
    out: list[RunRecord] = []
    for i, sc in enumerate(scenarios):
        run_id = f"{agent_id_for(sc.target, variant, arch)}:{version}:{sc.id}" + (f"@{profile}" if profile else "")
        fp = run_fingerprint(sc, mode, brain_rates)
        if store is not None and resume and store.has_run(run_id):
            existing = store.get_run(run_id)
            # reuse a saved run only if the same code, config and scenario produced it
            if existing is not None and existing.state_after.get("fingerprint") == fp:
                out.append(existing)
                continue
        rec = run_one(sc, version, variant=variant, preflight=preflight, mode=mode,
                      brain_rates=brain_rates, cassette=cassette, profile=profile, arch=arch)
        rec.state_after["fingerprint"] = fp
        if store is not None:
            store.save_run(rec, rec.state_after.get("model", ""))
        out.append(rec)
        if progress:
            progress(i + 1, len(scenarios))
    return out

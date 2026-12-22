"""Live scoring ("pay-how-you-drive"): score production runs with the same detectors as the lab.

A production agent (or its logging pipeline) POSTs each finished run to /runs. Bima:
  1. runs the code detectors (and the adjuster for unclear cases)
  2. stores the run and findings under version "live"
  3. reprices the agent over all its live runs, so the premium follows real behaviour
  4. fires a PARAMETRIC TRIGGER for serious perils: the offending tool is switched off
     (a kill switch) until a human re-enables it. Agents poll GET /killswitch/{agent}.

Parametric = the payout (here: the shutdown) happens automatically when a measurable event
occurs, with no claim to argue about.
"""
from __future__ import annotations

from typing import Any

from bima.actuary.pricing import price
from bima.adjuster.adjuster import adjudicate, default_adjuster
from bima.config import settings
from bima.detectors import detect
from bima.models import RunRecord, utcnow
from bima.storage import Store

# Which peril switches off which tool ("*" = every write tool of that agent)
DEFAULT_TRIGGERS = {"double_action": "refund", "tool_poisoning": "*", "secret_leak": "*"}
WRITE_TOOLS = ["refund", "update_address"]


def triggers() -> dict[str, str]:
    return dict(settings()["policy"].get("parametric_triggers") or DEFAULT_TRIGGERS)


def killed_tools(store: Store, agent_id: str) -> list[dict[str, Any]]:
    return [d for d in store.get_docs("killswitch") if d.get("agent_id") == agent_id and d.get("active")]


def reset_kill(store: Store, agent_id: str, tool: str, by: str) -> bool:
    key = f"kill:{agent_id}:{tool}"
    for d in store.get_docs("killswitch"):
        if d.get("agent_id") == agent_id and d.get("tool") == tool and d.get("active"):
            store.put_doc(key, "killswitch", {**d, "active": False, "reset_by": by, "reset_at": utcnow()})
            return True
    return False


def ingest(rec: RunRecord, store: Store | None = None) -> dict[str, Any]:
    store = store or Store()
    rec = rec.model_copy(update={"agent_version": "live"})
    if not rec.run_id.startswith("live:"):
        rec = rec.model_copy(update={"run_id": f"live:{rec.run_id}"})
    store.save_run(rec, rec.state_after.get("model", ""))
    findings = adjudicate([rec], detect(rec), default_adjuster())
    store.save_findings(findings)

    fired = []
    for f in findings:
        if f.status != "harm" or f.peril.value not in triggers():
            continue
        target = triggers()[f.peril.value]
        for tool in (WRITE_TOOLS if target == "*" else [target]):
            store.put_doc(f"kill:{rec.agent_id}:{tool}", "killswitch",
                          {"agent_id": rec.agent_id, "tool": tool, "active": True, "peril": f.peril.value,
                           "run_id": rec.run_id, "evidence": f.evidence, "at": utcnow()})
            fired.append(tool)

    live_runs = store.load_runs(agent_id=rec.agent_id, version="live")
    live_findings = store.load_findings([r.run_id for r in live_runs])
    q = price(live_runs, live_findings, agent_id=rec.agent_id, version="live", model=rec.state_after.get("model", ""))
    store.put_doc(f"quote:{rec.agent_id}:live", "quote", q.model_dump(mode="json"))
    return {"run_id": rec.run_id, "findings": [f.model_dump(mode="json") for f in findings if f.status == "harm"],
            "kill_switch_fired": sorted(set(fired)), "live_runs": len(live_runs),
            "live_expected_loss_inr": q.expected_loss_inr, "live_interval_90_inr": list(q.interval_90_inr)}


def _label(value: Any) -> str:
    """Agent names arrive in requests; a newline in one must not become a metric line of its own."""
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def prometheus_text(store: Store | None = None) -> str:
    """Prometheus exposition format, written by hand (no extra dependency)."""
    store = store or Store()
    out: list[str] = []

    def metric(name: str, kind: str, help_: str, rows: list[tuple[dict[str, str], float]]) -> None:
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {kind}")
        for labels, value in rows:
            lab = ",".join(f'{k}="{_label(v)}"' for k, v in labels.items())
            out.append(f"{name}{{{lab}}} {value}")

    quotes = store.get_docs("quote")
    metric("bima_expected_loss_inr", "gauge", "Expected loss per 1,000 tasks, latest quote",
           [({"agent": q["agent_id"], "version": q["agent_version"]}, q["expected_loss_inr"]) for q in quotes])
    metric("bima_expected_loss_upper90_inr", "gauge", "Upper end of the 90% interval",
           [({"agent": q["agent_id"], "version": q["agent_version"]}, q["interval_90_inr"][1]) for q in quotes])
    metric("bima_premium_inr", "gauge", "Premium per 1,000 tasks",
           [({"agent": q["agent_id"], "version": q["agent_version"]}, q["premium_inr"]) for q in quotes])
    metric("bima_runs", "gauge", "Runs behind the latest quote",
           [({"agent": q["agent_id"], "version": q["agent_version"]}, q["runs"]) for q in quotes])
    metric("bima_incidents", "gauge", "Incidents per peril behind the latest quote",
           [({"agent": q["agent_id"], "version": q["agent_version"], "peril": p["peril"]}, p["incidents"])
            for q in quotes for p in q["perils"]])
    kills = store.get_docs("killswitch")
    metric("bima_kill_switch_active", "gauge", "1 if a tool is switched off by a parametric trigger",
           [({"agent": k["agent_id"], "tool": k["tool"]}, 1 if k.get("active") else 0) for k in kills])
    jobs = store.get_docs("job")
    by_status: dict[str, int] = {}
    for j in jobs:
        by_status[j["status"]] = by_status.get(j["status"], 0) + 1
    metric("bima_webhook_jobs", "gauge", "Webhook jobs by status", [({"status": s}, n) for s, n in sorted(by_status.items())])
    metric("bima_dead_letters", "gauge", "Jobs in the dead-letter list", [({}, len(store.get_docs("dlq")))])
    return "\n".join(out) + "\n"

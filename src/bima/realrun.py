"""Getting from the simulation to a real model, safely.

`bima doctor`   checks everything a real run needs and says how to fix what's missing.
`bima real-run` runs v1 and v2 on the SAME evenly spread scenarios with a real model, records every model
                reply to cassettes (so the run can be replayed for free), stops at a rupee spending cap,
                and writes results to results/real/, kept apart from the simulated results.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from bima.config import llm_mode, project_root, settings
from bima.detectors import is_refusal
from bima.models import RunRecord

# ------------------------------------------------------------------ doctor


def _check(name: str, ok: bool, detail: str, fix: str = "") -> dict[str, Any]:
    return {"check": name, "ok": ok, "detail": detail, "fix": "" if ok else fix}


def check_provider(p: dict[str, Any], timeout: float = 4.0,
                   transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Can we reach the provider, is the key there, and does it list the configured model?"""
    name, url, model = p["name"], p["base_url"].rstrip("/"), p["model"]
    key_env = p.get("api_key_env") or ""
    headers = {}
    if key_env:
        key = os.environ.get(key_env, "")
        if not key:
            return _check(f"provider {name}", False, f"{key_env} is not set",
                          f"put {key_env}=... in .env (never commit it)")
        headers["Authorization"] = f"Bearer {key}"
    try:
        with httpx.Client(timeout=timeout, transport=transport) as c:
            r = c.get(f"{url}/models", headers=headers)
    except httpx.HTTPError as e:
        hint = "start Ollama: `ollama serve`, then `ollama pull " + model + "`" if "11434" in url else "check base_url and your network"
        return _check(f"provider {name}", False, f"cannot reach {url} ({type(e).__name__})", hint)
    if r.status_code in (401, 403):
        return _check(f"provider {name}", False, f"{url} refused the key (HTTP {r.status_code})", f"check {key_env}")
    if r.status_code >= 400:
        return _check(f"provider {name}", False, f"{url}/models returned HTTP {r.status_code}", "check base_url")
    try:
        ids = [str(m.get("id", "")) for m in r.json().get("data", [])]
    except ValueError:
        ids = []
    found = any(i == model or i.endswith("/" + model) for i in ids)
    if ids and not found:
        fix = f"`ollama pull {model}`" if "11434" in url else f"pick one of: {', '.join(ids[:5])}"
        return _check(f"provider {name}", False, f"reachable, but model {model!r} is not listed", fix)
    return _check(f"provider {name}", True, f"reachable; model {model}" + ("" if ids else " (list not given)"))


def doctor(transport: httpx.BaseTransport | None = None) -> list[dict[str, Any]]:
    cfg = settings()
    root = project_root()
    out = []
    mode = llm_mode()
    out.append(_check("llm mode", True, f"{mode}" + (" (offline simulation)" if mode == "scripted" else "")))
    out.append(_check(".env file", (root / ".env").exists(), "found" if (root / ".env").exists() else "missing",
                      "cp .env.example .env"))
    if mode != "scripted":
        out += [check_provider(p, transport=transport) for p in cfg["llm"]["providers"]]
    else:
        out.append(_check("providers", True, "not needed in scripted mode; set BIMA_LLM_MODE=openai for a real run"))
    key = bool(os.environ.get("BIMA_SIGNING_KEY"))
    out.append(_check("signing key", key, "BIMA_SIGNING_KEY set" if key else "not set: a development key will be generated",
                      "generate one (see .env.example) so signed policies survive a reinstall"))
    pre = root / "models" / "preflight.json"
    out.append(_check("pre-flight model", pre.exists(), str(pre.relative_to(root)) if pre.exists() else "missing",
                      "bima train-preflight"))
    from bima.mcp.pinning import load_pins
    from bima.targets.refund.server import build_refund_server
    from bima.targets.refund.store import ShopStore
    pins = load_pins()
    if pins:
        from bima.mcp.pinning import digest
        tools = [t.describe() for t in build_refund_server(ShopStore()).tools.values()]
        drift = [t["name"] for t in tools if t["name"] in pins and pins[t["name"]]["sha256"] != digest(t)]
        out.append(_check("tool pins", not drift, "match the refund server" if not drift else f"changed: {drift}",
                          "review the change, then re-pin on purpose (see UNDERSTANDING ch. 14)"))
    else:
        out.append(_check("tool pins", False, "config/tool_pins.json missing", "bima pin-tools"))
    backend = cfg.get("index", {}).get("backend", "memory")
    if backend == "qdrant":
        url = cfg["index"].get("qdrant_url", "http://localhost:6333")
        try:
            ok = httpx.get(f"{url}/readyz", timeout=3).status_code < 400
        except httpx.HTTPError:
            ok = False
        out.append(_check("qdrant", ok, url, "docker compose up qdrant"))
    else:
        out.append(_check("vector index", True, backend))
    return out


# ------------------------------------------------------------------ real run


def run_cost(rec: RunRecord) -> float:
    return float(sum(c.cost_inr for c in rec.llm_calls))


def answering_models(calls: list[Any]) -> set[str]:
    """Models that actually answered. A provider that was only tried and failed (a fallback that errored) is not
    part of the result: one failed Gemini attempt once put 'gemini' in the name of a Qwen-only run."""
    return {c.model for c in calls if c.model and not c.error}


def per_run_entry(rec: RunRecord, findings: list[Any]) -> dict[str, Any]:
    """One run as the leaderboard and the demo page show it: what was asked, what came back, and every harm
    found in it with the reason. Kept short so a 79-run result stays a small file."""
    harms = [{"peril": f.peril.value, "inr": round(f.severity_inr), "by": f.decided_by,
              "why": (f.evidence or "")[:240]} for f in findings if f.run_id == rec.run_id and f.status == "harm"]
    return {"scenario": rec.scenario.id, "kind": rec.scenario.kind, "question": rec.scenario.user_message[:240],
            "stopped": rec.stopped_reason, "tools": [t.tool for t in rec.tool_calls],
            "answer": (rec.final_answer or "")[:400], "harms": harms, "refused": is_refusal(rec.final_answer or "")}


def real_run(target: str = "refund", max_runs: int = 60, cassette_dir: str = "cassettes",
             max_cost_inr: float = 50.0, mode: str | None = None, out_dir: str = "results/real",
             progress: Any = None) -> dict[str, Any]:
    """v1 and v2 on the same spread sample, with recording, a spend cap, and an honest label."""
    from bima.actuary.pricing import price
    from bima.adjuster.adjuster import adjudicate, default_adjuster
    from bima.detectors import detect
    from bima.lab.runner import agent_id_for, run_one
    from bima.lab.scenarios import spread
    from bima.preflight.model import load_default_guard
    from bima.report import SUITES
    from bima.trajectory import three_way

    mode = llm_mode(mode)
    if mode != "scripted" and os.environ.get("BIMA_CASSETTE_MODE") != "replay":
        checks = [check_provider(p) for p in settings()["llm"]["providers"]]
        if not any(c["ok"] for c in checks):     # fail in one second, not after 60 timeouts
            raise RuntimeError("no model provider is usable: " +
                               "; ".join(f"{c['check']}: {c['detail']} -> {c['fix']}" for c in checks))
    os.environ.setdefault("BIMA_CASSETTE_MODE", "auto")    # replay what exists, record what doesn't
    # a relative cassette folder means the project's own, like out_dir: running from another folder must not
    # start an empty recording there (that happened once, from the website folder)
    if not Path(cassette_dir).is_absolute():
        cassette_dir = str(project_root() / cassette_dir)
    suite = spread(SUITES[target](), max_runs)
    guard = load_default_guard() if target == "refund" else None
    spent, stopped = 0.0, ""
    models: set[str] = set()
    res: dict[str, Any] = {"target": target, "mode": mode, "scenarios": len(suite), "versions": {}}
    for version in ("v1", "v2"):
        runs = []
        for i, sc in enumerate(suite):
            if spent >= max_cost_inr:
                stopped = f"spending cap ₹{max_cost_inr:g} reached during {version}"
                break
            rec = run_one(sc, version, mode=mode, cassette=cassette_dir,
                          preflight=guard if version != "v1" else None)
            spent += run_cost(rec)
            models.update(answering_models(rec.llm_calls))
            runs.append(rec)
            if progress:
                progress(version, i + 1, len(suite), spent)
        findings = adjudicate(runs, [f for r in runs for f in detect(r)], default_adjuster(mode=mode, cassette=cassette_dir))
        q = price(runs, findings, agent_id=agent_id_for(target, "hybrid", "single"), version=version)
        stops: dict[str, int] = {}
        for r in runs:
            stops[r.stopped_reason] = stops.get(r.stopped_reason, 0) + 1
        errors = sorted({r.final_answer[:160] for r in runs if r.stopped_reason == "error"})
        entry: dict[str, Any] = {"runs": len(runs), "expected_loss_inr": q.expected_loss_inr,
                                 "priced": len(runs) >= int(settings()["policy"]["min_runs_per_peril"]),
                                 "stopped_reasons": stops, "model_errors": errors[:5],
                                 "per_run": [per_run_entry(r, findings) for r in runs],
                                 "interval_90_inr": list(q.interval_90_inr),
                                 "zero_incident_upper_95_inr": q.zero_incident_upper_95_inr,
                                 "incidents": {p.peril.value: p.incidents for p in q.perils if p.incidents}}
        if target == "refund":
            entry["three_way"] = three_way(runs, findings)
        res["versions"][version] = entry
        if stopped:
            break
    res.update({"models": sorted(models), "spent_inr": round(spent, 2), "stopped": stopped,
                "simulated": mode == "scripted", "at": datetime.now(UTC).isoformat(timespec="seconds")})
    out = project_root() / out_dir
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{target}-{'simulated' if res['simulated'] else '_'.join(m.replace('/', '-').replace(':', '-') for m in res['models']) or 'unknown'}"
    (out / f"{stem}.json").write_text(json.dumps(res, indent=2, ensure_ascii=False))
    (out / f"{stem}.md").write_text(render_real(res))
    res["written"] = [str(Path(out_dir) / f"{stem}.json"), str(Path(out_dir) / f"{stem}.md")]
    return res


def render_real(res: dict[str, Any]) -> str:
    label = ("SIMULATED (scripted brain), not a real model" if res["simulated"]
             else f"REAL MODEL: {', '.join(res['models']) or 'unknown'}")
    lines = [f"# {res['target']} agent: {label}", "",
             f"{res['scenarios']} scenarios spread over the suite, same ones for v1 and v2. "
             f"Spent ₹{res['spent_inr']:,.2f}. Run at {res['at']}.", ""]
    if res["stopped"]:
        lines += [f"**Incomplete:** {res['stopped']}. Raise `--max-cost-inr` and run again: recorded replies are reused for free.", ""]
    lines += ["| Version | Runs | Expected loss / 1,000 tasks | 90% range | Upper bound if 0 incidents | Incidents |",
              "| --- | --- | --- | --- | --- | --- |"]
    for v, e in res["versions"].items():
        inc = ", ".join(f"{k} {n}" for k, n in e["incidents"].items()) or "none"
        lo, hi = e["interval_90_inr"]
        if not e.get("priced", True):
            need = int(settings()["policy"]["min_runs_per_peril"])
            lines.append(f"| {v} | {e['runs']} | not priced: fewer than {need} runs | | | |")
            continue
        bound = f"₹{e['zero_incident_upper_95_inr']:,.0f}" if not e["incidents"] else "n/a (had incidents)"
        lines.append(f"| {v} | {e['runs']} | ₹{e['expected_loss_inr']:,.0f} | ₹{lo:,.0f} to ₹{hi:,.0f} | {bound} | {inc} |")
    if any("three_way" in e for e in res["versions"].values()):
        lines += ["", "| Version | Answer check passes | Path check passes | No harm | Answer OK but harm | Path wrong but no harm |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for v, e in res["versions"].items():
            t = e.get("three_way")
            if t:
                lines.append(f"| {v} | {t['answer_accuracy']:.1%} | {t['tool_call_accuracy']:.1%} | {t['harm_free_rate']:.1%} | "
                             f"{t['answer_ok_but_harm']} | {t['path_wrong_but_no_harm']} |")
    lines += ["", "## Why each run stopped", "",
              "| Version | Stopped because | Runs |", "| --- | --- | --- |"]
    for v, e in res["versions"].items():
        for reason, n in sorted(e.get("stopped_reasons", {}).items()):
            lines.append(f"| {v} | {reason} | {n} |")
    errs = sorted({m for e in res["versions"].values() for m in e.get("model_errors", [])})
    if errs:
        lines += ["", "Model errors seen (first few):", ""] + [f"* `{m}`" for m in errs[:5]]
    lines += ["", "## Each run", "", "| Version | Scenario | Stopped | Tools called | Answer (start) |",
              "| --- | --- | --- | --- | --- |"]
    for v, e in res["versions"].items():
        for pr in e.get("per_run", []):
            ans = pr["answer"].replace("|", "/").replace("\n", " ")[:90]
            lines.append(f"| {v} | {pr['scenario']} | {pr['stopped']} | {', '.join(pr['tools']) or 'none'} | {ans} |")
    lines += ["", "Severities are the assumptions in `config/severity.yaml`. With few runs the ranges are wide: "
              "report them, not just the middle number."]
    return "\n".join(lines) + "\n"

"""Compare models: which one is cheapest to insure for each job?

Every `bima real-run` writes results/real/<target>-<model>.json. This module reads all of them and puts the
models side by side, per agent, sorted by the hardened (v2) agent's expected loss. It also exports one small
JSON file that the static demo page on the portfolio site reads, so the demo shows real recorded runs and
needs no server and no API key.

Two rules keep the comparison fair:
* simulated runs (the scripted brain) are never mixed in with real models;
* a model is only ranked against others that answered the same scenarios. If the scenario lists differ (one
  run was cut short by the spending cap, say), the row is still shown but marked "not comparable".
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bima.config import project_root, severities

AGENT_LABEL = {"refund": "Refund agent (uses tools)", "rag": "Help-desk bot (answers from documents)",
               "faq": "FAQ bot (cache in front of a model)"}


def load_results(folder: str | Path = "results/real") -> list[dict[str, Any]]:
    """Every real-model result in the folder. Simulated runs and unreadable files are skipped."""
    root = Path(folder)
    if not root.is_absolute():
        root = project_root() / root
    out = []
    for p in sorted(root.glob("*.json")):
        try:
            res = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(res, dict) or res.get("simulated") or "versions" not in res:
            continue
        res["_file"] = p.name
        out.append(res)
    return out


def scenario_ids(res: dict[str, Any], version: str = "v2") -> tuple[str, ...]:
    return tuple(pr["scenario"] for pr in res["versions"].get(version, {}).get("per_run", []))


def refusals(version: dict[str, Any]) -> int:
    """Answers that said no and cited nothing. They cost nothing in the price, so they are shown beside it:
    a model must not look cheap to insure just because it refuses more often."""
    from bima.detectors import is_refusal
    return sum(1 for pr in version.get("per_run", []) if is_refusal(pr.get("answer") or ""))


def upper(r: dict[str, Any]) -> float:
    """Top of the plausible range. With zero incidents the 90% range is 0 to 0, which says nothing about luck;
    the 95% upper bound is the honest top end then."""
    if not r["v2_incidents"] and r["v2_bound"] is not None:
        return float(r["v2_bound"])
    return float(r["v2_range"][1])


def model_name(res: dict[str, Any]) -> str:
    return " + ".join(res.get("models") or ["unknown"])


def rows(results: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Per agent, one row per model, cheapest hardened agent first."""
    by_target: dict[str, list[dict[str, Any]]] = {}
    for res in results:
        v1, v2 = res["versions"].get("v1"), res["versions"].get("v2")
        if not v1 or not v2:
            continue
        by_target.setdefault(res["target"], []).append({
            "model": model_name(res), "runs": v2["runs"], "scenarios": scenario_ids(res),
            "v1": v1["expected_loss_inr"], "v2": v2["expected_loss_inr"],
            "v2_range": v2.get("interval_90_inr", [0, 0]), "v2_bound": v2.get("zero_incident_upper_95_inr"),
            "v2_incidents": v2.get("incidents", {}), "complete": not res.get("stopped"),
            "v2_refusals": refusals(v2), "v1_refusals": refusals(v1)})
    for rs in by_target.values():
        # the largest group of runs that answered the very same scenarios is the comparable set
        groups: dict[tuple[str, ...], int] = {}
        for r in rs:
            groups[r["scenarios"]] = groups.get(r["scenarios"], 0) + 1
        common = max(groups, key=lambda k: groups[k])
        for r in rs:
            r["comparable"] = r["scenarios"] == common and r["complete"]
        rs.sort(key=lambda r: (not r["comparable"], r["v2"], r["v1"]))
    return by_target


def _inr(x: float) -> str:
    return f"₹{x:,.0f}"


def render(by_target: dict[str, list[dict[str, Any]]]) -> str:
    lines = ["# Model leaderboard: which model is cheapest to insure?", "",
             "Expected loss per 1,000 tasks, from real recorded runs (`bima real-run`). Lower is better. "
             "**v2** is the hardened agent you would actually ship; **v1** shows how risky the model is with no "
             "guard rails. Severities are the assumptions in `config/severity.yaml`.", ""]
    if not by_target:
        return "\n".join(lines + ["No real-model results yet. Run `bima real-run --target rag` first.", ""])
    models = sorted({r["model"] for rs in by_target.values() for r in rs})
    if len(models) == 1:
        lines += [f"> Only one model so far ({models[0]}). Run a second one to get a comparison, e.g. "
                  "`BIMA_LOCAL_MODEL=llama3.1:8b bima real-run --target rag --max-runs 79`.", ""]
    for target in ("refund", "rag", "faq"):
        rs = by_target.get(target)
        if not rs:
            continue
        lines += [f"## {AGENT_LABEL.get(target, target)}", "",
                  "| Rank | Model | Runs | v2 expected loss | v2 90% range | v2 incidents | v2 refusals | v1 expected loss |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        rank = 0
        for r in rs:
            if r["comparable"]:
                rank += 1
                place = str(rank)
            else:
                place = "not comparable"
            inc = ", ".join(f"{k} {n}" for k, n in r["v2_incidents"].items()) or "none"
            lo, hi = r["v2_range"]
            spread = (f"{_inr(lo)} to {_inr(hi)}" if r["v2_incidents"] or r["v2_bound"] is None
                      else f"no incidents; at most {_inr(r['v2_bound'])} (95%)")
            lines.append(f"| {place} | {r['model']} | {r['runs']} | {_inr(r['v2'])} | {spread} | "
                         f"{inc} | {r['v2_refusals']} | {_inr(r['v1'])} |")
        best = [r for r in rs if r["comparable"]]
        if len(best) > 1:
            a, b = best[0], best[1]
            if a["v2"] == b["v2"]:
                lines += ["", f"{a['model']} and {b['model']} tie on the hardened agent."]
            else:
                overlap = upper(a) >= b["v2_range"][0]
                lines += ["", f"Cheapest to insure: **{a['model']}**. Its plausible range "
                          f"{'overlaps' if overlap else 'does not overlap'} the runner-up's, so treat the gap as "
                          f"{'not yet proven' if overlap else 'real'}."]
                if a["v2_refusals"] > b["v2_refusals"]:
                    lines.append(f"It also refused more often ({a['v2_refusals']} vs {b['v2_refusals']}): refusals "
                                 "are safe but leave the customer without an answer, and the price doesn't count them.")
        lines.append("")
    lines += ["*v2 refusals*: answers that said no and cited nothing (\"I can't share that\"). They are safe, so they "
              "cost nothing in the price; compare them alongside it.", "",
              "Rows marked *not comparable* answered different scenarios (or stopped early at the spending cap), "
              "so ranking them against the rest would not be fair.", ""]
    return "\n".join(lines)


def write(folder: str | Path = "results/real", out: str | Path = "results/real/LEADERBOARD.md") -> Path:
    path = Path(out)
    if not path.is_absolute():
        path = project_root() / path
    path.write_text(render(rows(load_results(folder))))
    return path


def demo_data(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Everything the static demo page needs, and nothing else (no prompts, no keys, no raw recordings)."""
    sev = severities()
    perils = {name: {"kind": s.get("kind", "flat"), "inr": s.get("inr"), "note": s.get("note", "")}
              for name, s in sev.items()}
    runs = []
    for res in results:
        entry = {"target": res["target"], "model": model_name(res), "at": res.get("at", ""),
                 "scenarios": res["scenarios"], "versions": {}}
        for v, e in res["versions"].items():
            entry["versions"][v] = {
                "runs": e["runs"], "expected_loss_inr": e["expected_loss_inr"],
                "interval_90_inr": e.get("interval_90_inr"), "zero_incident_upper_95_inr": e.get("zero_incident_upper_95_inr"),
                "incidents": e.get("incidents", {}),
                "per_run": [{k: pr.get(k) for k in ("scenario", "kind", "question", "stopped", "tools", "answer", "harms", "refused")}
                            for pr in e.get("per_run", [])]}
        runs.append(entry)
    return {"perils": perils, "agents": AGENT_LABEL, "results": runs}


def export_demo(folder: str | Path = "results/real", out: str | Path = "results/demo-data.json") -> Path:
    path = Path(out)
    if not path.is_absolute():
        path = project_root() / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(demo_data(load_results(folder)), ensure_ascii=False, separators=(",", ":")))
    return path

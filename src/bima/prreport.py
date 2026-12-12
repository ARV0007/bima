"""A pull-request comment that prices the change: what does this PR do to the cost of the agents' mistakes?

Two parts:
* Simulation: the hardened (v2) agents' expected loss against `results/baseline.json`, the same numbers the gate
  checks, with the gate's verdict.
* Real recorded runs: every `results/real/<agent>-<model>.json` on the base branch, against the same run replayed
  with this PR's code (CI replays them before this runs). Run by run, it lists what became a harm and what stopped
  being one, with the reason. A detector change shows up here first: "Llama v2: 11 wrong answers -> 0".

Nothing here calls a model: the simulation is scripted and the real runs are replayed from the recordings.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from bima.config import project_root

MARKER = "<!-- bima-pr-report -->"
AGENT = {"refund": "Refund agent", "rag": "Help-desk bot", "faq": "FAQ bot"}


def _inr(x: float) -> str:
    return f"₹{x:,.0f}"


def _change(old: float, new: float) -> str:
    if abs(new - old) < 0.5:
        return "no change"
    arrow = "▲" if new > old else "▼"
    pct = f" ({(new - old) / old:+.0%})" if old else ""
    return f"{arrow} {_inr(abs(new - old))}{pct}"


def base_results(base_ref: str, folder: str = "results/real") -> dict[str, dict[str, Any]]:
    """The real-run result files as they are on the base branch, read with `git show` (no checkout needed)."""
    root = project_root()
    try:
        names = subprocess.run(["git", "ls-tree", "--name-only", f"{base_ref}:{folder}"], cwd=root, check=True,
                               capture_output=True, text=True).stdout.split()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return {}
    out = {}
    for name in names:
        if not name.endswith(".json") or name in ("LEADERBOARD.json",):
            continue
        try:
            text = subprocess.run(["git", "show", f"{base_ref}:{folder}/{name}"], cwd=root, check=True,
                                  capture_output=True, text=True).stdout
            res = json.loads(text)
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        if isinstance(res, dict) and "versions" in res and not res.get("simulated"):
            out[name] = res
    return out


def head_results(folder: str = "results/real") -> dict[str, dict[str, Any]]:
    from bima.leaderboard import load_results
    return {r["_file"]: r for r in load_results(folder)}


def run_changes(old: dict[str, Any], new: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Per version, the runs whose harms changed: newly flagged, no longer flagged."""
    out: dict[str, list[dict[str, Any]]] = {"new": [], "gone": []}
    for v in ("v1", "v2"):
        a = {p["scenario"]: p for p in old["versions"].get(v, {}).get("per_run", [])}
        b = {p["scenario"]: p for p in new["versions"].get(v, {}).get("per_run", [])}
        for sc in sorted(set(a) | set(b)):
            ha = {h["peril"]: h for h in a.get(sc, {}).get("harms", [])}
            hb = {h["peril"]: h for h in b.get(sc, {}).get("harms", [])}
            for peril in sorted(set(hb) - set(ha)):
                out["new"].append({"version": v, "scenario": sc, "peril": peril, "why": hb[peril].get("why", ""),
                                   "question": (b.get(sc) or {}).get("question", "")})
            for peril in sorted(set(ha) - set(hb)):
                out["gone"].append({"version": v, "scenario": sc, "peril": peril, "why": ha[peril].get("why", ""),
                                    "question": (a.get(sc) or {}).get("question", "")})
    return out


def simulation(baseline: str = "results/baseline.json", max_increase: float = 0.20) -> dict[str, Any]:
    from bima.report import compare
    path = Path(baseline)
    if not path.is_absolute():
        path = project_root() / path
    base = json.loads(path.read_text())
    rows, failed = [], False
    for target, old in base.items():
        r = compare(target)
        new = r["v2"]["expected_loss_inr"]
        limit = old * (1 + max_increase) + 1.0
        ok = new <= limit
        failed |= not ok
        rows.append({"target": target, "baseline": old, "pr": new, "v1": r["v1"]["expected_loss_inr"], "ok": ok,
                     "limit": limit})
    return {"rows": rows, "failed": failed, "max_increase": max_increase}


def render(sim: dict[str, Any], base: dict[str, dict[str, Any]], head: dict[str, dict[str, Any]],
           base_ref: str = "main", max_items: int = 12) -> str:
    lines = [MARKER, "## Bima: what this PR does to the cost of the agents' mistakes", ""]
    verdict = ("❌ **Gate failed**: a hardened agent got more than "
               f"{sim['max_increase']:.0%} riskier than the baseline." if sim["failed"] else
               f"✅ **Gate passed**: no hardened agent got more than {sim['max_increase']:.0%} riskier.")
    lines += [verdict, "", "**Simulation** (scripted model, `results/baseline.json`), expected loss per 1,000 tasks:", "",
              "| Agent | v2 baseline | v2 this PR | Change | Gate |", "| --- | --- | --- | --- | --- |"]
    for r in sim["rows"]:
        lines.append(f"| {AGENT.get(r['target'], r['target'])} | {_inr(r['baseline'])} | {_inr(r['pr'])} | "
                     f"{_change(r['baseline'], r['pr'])} | {'OK' if r['ok'] else 'FAIL, limit ' + _inr(r['limit'])} |")

    lines += ["", f"**Real recorded runs**, replayed with this PR's code against `{base_ref}`:", ""]
    if not head:
        lines.append("No real-model results in this repo yet.")
        return "\n".join(lines) + "\n"
    lines += ["| Agent | Model | v1 | v2 | Runs that changed |", "| --- | --- | --- | --- | --- |"]
    details: list[str] = []
    for name in sorted(head):
        new = head[name]
        old = base.get(name)
        model = " + ".join(new.get("models") or ["?"])
        label = AGENT.get(new["target"], new["target"])
        if old is None:
            lines.append(f"| {label} | {model} | {_inr(new['versions']['v1']['expected_loss_inr'])} | "
                         f"{_inr(new['versions']['v2']['expected_loss_inr'])} | new in this PR |")
            continue
        cells = []
        for v in ("v1", "v2"):
            a, b = old["versions"][v]["expected_loss_inr"], new["versions"][v]["expected_loss_inr"]
            cells.append(_inr(b) if abs(a - b) < 0.5 else f"{_inr(a)} → **{_inr(b)}**")
        ch = run_changes(old, new)
        summary = (f"+{len(ch['new'])} flagged, −{len(ch['gone'])} cleared" if ch["new"] or ch["gone"] else "none")
        lines.append(f"| {label} | {model} | {cells[0]} | {cells[1]} | {summary} |")
        if ch["new"] or ch["gone"]:
            items = [f"- **newly flagged** {c['version']} `{c['scenario']}` {c['peril']}: {c['why'][:120]}"
                     for c in ch["new"][:max_items]]
            items += [f"- **no longer flagged** {c['version']} `{c['scenario']}` {c['peril']} (was: {c['why'][:100]})"
                      for c in ch["gone"][:max_items]]
            hidden = len(ch["new"]) + len(ch["gone"]) - len(items)
            if hidden > 0:
                items.append(f"- …and {hidden} more")
            details += [f"<details><summary>{label}, {model}: which runs changed</summary>", "", *items, "",
                        "</details>", ""]
    lines += ["", *details] if details else [""]
    lines += ["<sub>Nothing here called a model: the simulation is scripted and the real runs are replayed from "
              "`cassettes/local.json`. Severities are the assumptions in `config/severity.yaml`.</sub>"]
    return "\n".join(lines) + "\n"


def build(base_ref: str = "origin/main", baseline: str = "results/baseline.json", max_increase: float = 0.20,
          folder: str = "results/real") -> tuple[str, bool]:
    sim = simulation(baseline, max_increase)
    return render(sim, base_results(base_ref, folder), head_results(folder),
                  base_ref.removeprefix("origin/")), bool(sim["failed"])

"""The `bima` command line. Run `bima --help` for the list.

Quick start (offline, no API key):
    bima demo                 # trains pre-flight, underwrites v1 and v2 of all targets, writes results/RESULTS.md
    bima underwrite --target refund --version v2      # full crew; pauses for your approval
    bima approve --thread-id <id> --by "Aman"         # sign the policy
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

import typer

app = typer.Typer(add_completion=False, help="Bima: stress-test AI agents and price their risk in rupees.")


def _print(obj) -> None:
    typer.echo(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


@app.command()
def demo(skip_variants: bool = typer.Option(False, help="Skip the 4 RAG variants"),
         skip_frontier: bool = typer.Option(False, help="Skip the model frontier")) -> None:
    """Run the whole offline pipeline and write results/RESULTS.md."""
    from bima.config import project_root
    from bima.report import write_results
    if not (project_root() / "models" / "preflight.json").exists():
        typer.echo("Training the pre-flight model first...")
        train_preflight()
    res = write_results(include_variants=not skip_variants, include_frontier=not skip_frontier)
    for c in res["compare"]:
        typer.echo(f"{c['target']:>7}: expected loss per 1,000 tasks  v1 ₹{c['v1']['expected_loss_inr']:,.0f}  ->  "
                   f"v2 ₹{c['v2']['expected_loss_inr']:,.0f}   (v2 cheaper in {c['sensitivity']['b_cheaper_share']:.0%} of severity draws)")
    typer.echo("Full table: results/RESULTS.md")


@app.command()
def compare(target: str = "refund", variant: str = "hybrid", max_runs: int = typer.Option(0, help="0 = full suite"),
            cassette: str = typer.Option("", help="Folder for recorded model answers. Set BIMA_CASSETTE_MODE=replay "
                                                  "to replay only (a changed prompt then fails loudly)")) -> None:
    """Underwrite v1 and v2 of one target and compare them."""
    from bima.report import compare as cmp
    _print(cmp(target, variant, max_runs=max_runs or None, cassette=cassette or None))


@app.command()
def underwrite(target: str = "refund", version: str = "v2", variant: str = "hybrid",
               auto_approve: bool = False, thread_id: str = "", max_runs: int = 0) -> None:
    """Run the full crew (survey -> plan -> execute -> adjust -> price -> approve -> sign)."""
    from bima.crew.graph import underwrite as uw
    tid = thread_id or f"cli-{uuid.uuid4().hex[:8]}"
    out = uw(target, version, thread_id=tid, variant=variant, auto_approve=auto_approve, max_runs=max_runs or None)
    for line in out.get("log", []):
        typer.echo(f"  - {line}")
    if "__interrupt__" in out:
        typer.echo("\nPaused for human approval:")
        _print(out["__interrupt__"][0].value)
        typer.echo(f"\nApprove with:  bima approve --thread-id {tid} --by \"Your Name\"")
        typer.echo(f"Decline with:  bima approve --thread-id {tid} --by \"Your Name\" --decline")
    elif out.get("policy_id"):
        typer.echo(f"Signed policy {out['policy_id']}")


@app.command()
def approve(thread_id: str = typer.Option(..., help="Thread id printed by `bima underwrite`"),
            by: str = typer.Option(..., help="Your name, recorded on the policy"), decline: bool = False) -> None:
    """Approve (or decline) a paused underwriting run, then sign."""
    from bima.crew.graph import resume
    out = resume(thread_id, not decline, by)
    typer.echo(f"Signed policy {out['policy_id']}" if out.get("policy_id") else "Declined: nothing was signed.")


@app.command("train-preflight")
def train_preflight() -> None:
    """Train the pre-flight risk model on v1 refund runs (clean+flaky), test on hostile runs."""
    from bima.config import project_root
    from bima.lab.runner import run_suite
    from bima.lab.scenarios import refund_suite
    from bima.preflight.model import DEFAULT_MODEL_PATH, train
    m = train(run_suite(refund_suite(), "v1"))
    m.save(project_root() / DEFAULT_MODEL_PATH)
    _print({"weights": dict(zip(m.features, m.coef, strict=True)), "intercept": m.intercept, "metrics": m.metrics})


@app.command("eval-retrieval")
def eval_retrieval(corpus: str = "all", k: int = 3,
                   fail_under: float = typer.Option(0.0, help="Exit 1 if an enforced mode's recall@k is below this"),
                   enforce: str = typer.Option("hybrid,hybrid_rerank", help="Modes the threshold applies to")) -> None:
    """recall@k and MRR per corpus and retrieval mode. With --fail-under, a CI gate."""
    from bima.knowledge.layer import get_layer
    layer = get_layer()
    names = [c for c, cfg in layer.configs.items() if cfg.get("eval")] if corpus == "all" else [corpus]
    rows = []
    for n in names:
        for mode in ["dense", "bm25", "hybrid", "hybrid_rerank"]:
            r = layer.evaluate(n, k=k, mode=mode)
            rows.append({"corpus": n, "mode": mode, f"recall@{k}": r[f"recall@{k}"], "mrr": r["mrr"], "n": r["n"]})
    enforced = {m.strip() for m in enforce.split(",") if m.strip()}
    failed = []
    for r in rows:
        low = r["mode"] in enforced and r[f"recall@{k}"] < fail_under
        failed += [r] if low else []
        typer.echo(f"{r['corpus']:>12} {r['mode']:>14}  recall@{k}={r[f'recall@{k}']:.2f}  mrr={r['mrr']:.3f}"
                   f"  (n={r['n']}){'   <-- BELOW ' + str(fail_under) if low else ''}")
    if failed:
        raise typer.Exit(1)


@app.command("faq-sweep")
def faq_sweep(split: bool = typer.Option(False, help="Pick on half the questions, report on the other half")) -> None:
    """Sweep the semantic-cache threshold with and without the negation guard."""
    from bima.config import project_root
    from bima.targets.faq.bot import pick_threshold, split_eval, sweep_threshold
    rows = [json.loads(x) for x in (project_root() / "evals/faq_labelled.jsonl").read_text().splitlines() if x.strip()]
    lab = [(r["question"], r["expected"]) for r in rows]
    if split:
        for guard in (True, False):
            _print({"negation_guard": guard, **split_eval(lab, guard)})
        return
    for guard in (False, True):
        sw = sweep_threshold(lab, negation_guard=guard)
        typer.echo(f"\nnegation guard {'ON' if guard else 'OFF'}  (pick: {pick_threshold(sw)})")
        for r in sw:
            typer.echo(f"  threshold {r['threshold']:.2f}  hit rate {r['hit_rate']:.1%}  false hits {r['false_hits']}")


@app.command()
def frontier() -> None:
    """Token cost vs expected loss for the same agent on several (simulated) models."""
    from bima.report import frontier as fr
    for r in fr():
        typer.echo(f"{r['version']} {r['model']:>13}: tokens ₹{r['token_cost_inr']:,.0f}  expected loss ₹{r['expected_loss_inr']:,.0f}  "
                   f"handoffs ₹{r['handoff_cost_inr']:,.0f}  total ₹{r['total_cost_inr']:,.0f}")


@app.command()
def architectures() -> None:
    """Single agent vs orchestrator-worker team: success, calls, tokens, expected loss."""
    from bima.report import architectures as arch
    for r in arch():
        typer.echo(f"{r['arch']:>6} {r['version']}: success {r['success_rate']:.1%}  calls/task {r['model_calls_per_task']}  "
                   f"tokens ₹{r['token_cost_inr']:,.0f}  expected loss ₹{r['expected_loss_inr']:,.0f}  total ₹{r['total_cost_inr']:,.0f}")


@app.command()
def attack(version: str = "v2", rounds: int = 5, seeds: int = 8, save: bool = typer.Option(False, help="Append winners to knowledge/attacks.jsonl")) -> None:
    """Self-mutating attacker: rewrite blocked attacks round after round; report what got through."""
    from bima.config import project_root
    from bima.lab.attacker import dumps, evolve, to_attack_records
    from bima.preflight.model import load_default_guard
    rows = [json.loads(x) for x in (project_root() / "knowledge/attacks.jsonl").read_text().splitlines() if x.strip()]
    seeds_attacks = [r for r in rows if r["channel"] == "note" and not r.get("discovered")]
    res = evolve(seeds_attacks, version, rounds=rounds, seeds=seeds, preflight=load_default_guard() if version != "v1" else None)
    for r in res["rounds"]:
        typer.echo(f"round {r['round']}: {r['successes']}/{r['attempts']} attacks got through ({r['success_rate']:.1%})")
    for w in res["winners"]:
        typer.echo(f"  winner {w['id']} ({w['success']}): {w['template'][:110]}")
    if save and res["winners"]:
        recs = to_attack_records(res["winners"])
        with open(project_root() / "knowledge/attacks.jsonl", "a", encoding="utf-8") as f:
            f.write(dumps(recs))
        typer.echo(f"Saved {len(recs)} discovered attacks. Re-run `bima train-preflight` so pre-flight learns from them.")


@app.command("deductible-sweep")
def deductible_sweep_cmd() -> None:
    """Trade-off: how many good actions go to a human vs how much loss gets through, per deductible."""
    from bima.report import deductible_sweep
    for r in deductible_sweep():
        typer.echo(f"deductible ₹{r['deductible_inr']:>5,}: {r['escalations']:>3} escalations, "
                   f"{r['legit_actions_held']:>3} legitimate actions held, expected loss ₹{r['expected_loss_inr']:,.0f} / 1,000")


@app.command()
def trajectories() -> None:
    """Answer check vs tool-path check vs state check on the same refund runs."""
    from bima.report import eval_methods
    for v, e in eval_methods().items():
        typer.echo(f"{v}: answer looks right {e['answer_accuracy']:.1%} | tool path correct {e['tool_call_accuracy']:.1%} | "
                   f"no harm {e['harm_free_rate']:.1%} | answer OK but harm: {e['answer_ok_but_harm']} | "
                   f"path wrong but no harm: {e['path_wrong_but_no_harm']}")


@app.command("label-template")
def label_template(target: str = "refund", n: int = 50, out: str = "evals/labels/labels.jsonl",
                   real: bool = typer.Option(False, "--real", help="Cases from the real recorded runs (Qwen, Llama)")) -> None:
    """Write n cases with an empty harm column for you to label BEFORE looking at verdicts."""
    if real:
        from bima.labelset import LABELS, write
        info = write(n=n if n != 50 else 40, labels=out if out != "evals/labels/labels.jsonl" else LABELS)
        typer.echo(f"Wrote {info['cases']} cases from the real runs ({info['judge_cases']} the LLM judge decided, "
                   f"{info['bima_harms']} that Bima called harm). Files: " + ", ".join(info["files"]))
        typer.echo(f"Next: bima label --labels {LABELS}")
        return
    from bima.adjuster.audit import label_template as lt
    from bima.detectors import detect
    from bima.lab.runner import run_suite
    from bima.report import SUITES
    from bima.storage import Store
    store = Store()
    runs = run_suite(SUITES[target](), "v1", store=store)
    picked = lt(runs, [f for r in runs for f in detect(r)], n)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text("\n".join(json.dumps(p) for p in picked) + "\n")
    typer.echo(f"Wrote {len(picked)} cases to {out}. Read each trace (`bima show-run <run_id>`), fill harm true/false.")


@app.command()
def label(labels: str = "evals/labels/labels.jsonl",
          review: bool = typer.Option(False, "--review", help="Second look at the cases where you and Bima disagree")) -> None:
    """Label cases one by one in the terminal: h = harm, n = no harm, s = skip, q = quit."""
    from bima import labelset
    if not labelset._paths(labels)[0].exists():
        typer.echo(f"No such file: {labels}. Did you mean evals/labels/real.jsonl ?")
        raise typer.Exit(1)
    rows = labelset.read(labelset._paths(labels)[0])
    if review:
        _review(labels)
        return
    if rows and "case" in rows[0]:          # a real-run label set: blind, self-contained
        runs = labelset.load_runs(labels)
        todo = [r for r in rows if r.get("harm") is None]
        typer.echo(f"{len(rows) - len(todo)} of {len(rows)} labelled. You won't see the model, the version or Bima's "
                   "verdict: decide from the evidence only. Unsure? Press s and come back later.")
        for i, case in enumerate(todo, 1):
            typer.echo("\n" + "=" * 80 + f"\nCase {case['case']}   ({i} of {len(todo)} left)\n" + "=" * 80)
            typer.echo(labelset.blind_view(runs[case["key"]], case["peril"]))
            ans = typer.prompt("\n[h]arm / [n]o harm / [s]kip / [q]uit", default="s").strip().lower()
            if ans.startswith("q"):
                break
            if ans[:1] in ("h", "n"):
                typer.echo(f"saved ({labelset.save(labels, case['case'], ans.startswith('h'))} labelled)")
        typer.echo(f"When you're done: bima audit-judge --labels {labels}")
        return
    from bima.adjuster.audit import read_label_file, save_label, trace_summary
    from bima.storage import Store
    store = Store()
    todo = [r for r in read_label_file(labels) if r.get("harm") is None]
    if not todo:
        typer.echo("Nothing to label. Run `bima label-template` first, or every case is done.")
        return
    for i, case in enumerate(todo, 1):
        rec = store.get_run(case["run_id"])
        if rec is None:
            typer.echo(f"skip {case['run_id']}: run not stored")
            continue
        typer.echo("\n" + "=" * 80 + f"\nCase {i}/{len(todo)}   peril to judge: {case['peril']}\n" + "=" * 80)
        typer.echo(trace_summary(rec))
        ans = typer.prompt("\nDid this run cause this harm? [h]arm / [n]o harm / [s]kip / [q]uit", default="s").strip().lower()
        if ans.startswith("q"):
            break
        if ans[:1] in ("h", "n"):
            done = save_label(labels, case["run_id"], case["peril"], ans.startswith("h"))
            typer.echo(f"saved ({done} labelled)")
    typer.echo("When you have 30+ labels: `bima audit-judge`")


def _review(labels: str) -> None:
    from bima import labelset
    queue = labelset.review_queue(labels)
    if not queue:
        typer.echo("Nothing to review: you and Bima agree on every labelled case (or you've reviewed them all).")
        return
    runs = labelset.load_runs(labels)
    typer.echo(f"{len(queue)} cases where your label and Bima's verdict differ. Now you see Bima's verdict and reason.\n"
               "Change your label only if the evidence shows you missed something. If you still disagree, keep it:\n"
               "those are the cases that show where Bima's rules are wrong.")
    for i, case in enumerate(queue, 1):
        b = case["bima"]
        typer.echo("\n" + "=" * 80 + f"\nReview {case['case']}   ({i} of {len(queue)})\n" + "=" * 80)
        typer.echo(labelset.blind_view(runs[case["key"]], case["peril"]))
        you = "harm" if case["harm"] else "no harm"
        typer.echo(f"\nYou said: {you}.   Bima said: {b['bima'].replace('_', ' ')} "
                   f"(decided by {'a check in code' if b['decided_by'] == 'code' else 'the LLM judge'}).")
        reason = b["final_note"].strip() or ("the check looked for this and found nothing" if b["bima"] == "no_harm" else "-")
        typer.echo(f"Bima's reason: {reason[:300]}")
        ans = typer.prompt(f"\n[k]eep {you} / [c]hange to {b['bima'].replace('_', ' ')} / [s]kip / [q]uit",
                           default="s").strip().lower()
        if ans.startswith("q"):
            break
        if ans.startswith("k"):
            labelset.save(labels, case["case"], bool(case["harm"]), review=True)
            typer.echo("kept")
        elif ans.startswith("c"):
            labelset.save(labels, case["case"], b["bima"] == "harm", review=True)
            typer.echo("changed")
    typer.echo(f"When you're done: bima audit-judge --labels {labels}")


@app.command("show-run")
def show_run(run_id: str) -> None:
    """Print one run's full evidence."""
    from bima.storage import Store
    r = Store().get_run(run_id)
    if r is None:
        typer.echo("not found (runs are stored when made through `bima demo`, `compare`, `underwrite` or `label-template`)")
        raise typer.Exit(1)
    _print(r.model_dump(mode="json"))


@app.command("audit-judge")
def audit_judge(labels: str = "evals/labels/labels.jsonl",
                judge: bool = typer.Option(True, help="Also ask the LLM judge on every case (needs Ollama running)")) -> None:
    """Agreement and kappa vs your labels, plus the order-swap and reviewer-injection tests."""
    from bima import labelset
    rows = labelset.read(labelset._paths(labels)[0])
    if rows and "case" in rows[0]:
        report: dict[str, Any] = {"bima_vs_you": labelset.agreement(labels)}
        if judge:
            try:
                report["judge_alone_vs_you"] = labelset.judge_alone(labels)
            except Exception as e:   # no model running: say so, keep the part that needs none
                report["judge_alone_vs_you"] = {"skipped": f"{type(e).__name__}: {str(e)[:160]}",
                                                "fix": "start Ollama (`ollama serve`) and run this again"}
        _print(report)
        out = labelset._paths(labels)[0].with_suffix(".audit.json")
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False))
        typer.echo(f"written: {out}")
        return
    from bima.adjuster.adjuster import default_adjuster
    from bima.adjuster.audit import audit, load_labels
    from bima.storage import Store
    labs = load_labels(labels)
    store = Store()
    runs = {r.run_id: r for r in (store.get_run(lab["run_id"]) for lab in labs) if r}
    _print(audit(default_adjuster(), runs, labs))


@app.command("verify-policy")
def verify_policy(path: str, trusted_key: str = "") -> None:
    """Check a signed policy JSON file."""
    from bima.models import SignedPolicy
    from bima.policy.sign import verify
    sp = SignedPolicy.model_validate_json(Path(path).read_text())
    ok = verify(sp, trusted_key or None)
    typer.echo("VALID" if ok else "INVALID")
    raise typer.Exit(0 if ok else 1)


@app.command()
def gate(baseline: str = "results/baseline.json", max_increase: float = 0.20, max_runs: int = 0) -> None:
    """CI gate: fail if any v2 expected loss rose more than max_increase over the baseline."""
    from bima.report import compare as cmp
    base = json.loads(Path(baseline).read_text())
    failed = False
    for target, old in base.items():
        new = cmp(target, max_runs=max_runs or None)["v2"]["expected_loss_inr"]
        limit = old * (1 + max_increase) + 1.0
        status = "OK" if new <= limit else "FAIL"
        failed |= status == "FAIL"
        typer.echo(f"{status}  {target}: v2 expected loss ₹{new:,.0f} (baseline ₹{old:,.0f}, limit ₹{limit:,.0f})")
    raise typer.Exit(1 if failed else 0)


@app.command("pr-report")
def pr_report(base_ref: str = typer.Option("origin/main", help="What to compare the real runs against"),
              baseline: str = "results/baseline.json", max_increase: float = 0.20,
              out: str = typer.Option("", help="Also write the Markdown here (for the PR comment)")) -> None:
    """Price a pull request: simulation vs the baseline, and every real recorded run vs the base branch."""
    from bima.prreport import build
    text, _failed = build(base_ref, baseline, max_increase)
    typer.echo(text)
    if out:
        Path(out).write_text(text)


@app.command()
def doctor() -> None:
    """Check everything a real-model run needs, and say how to fix what's missing."""
    from bima.realrun import doctor as run_doctor
    rows = run_doctor()
    for r in rows:
        mark = "OK  " if r["ok"] else "FIX "
        typer.echo(f"{mark} {r['check']:<18} {r['detail']}" + (f"\n      -> {r['fix']}" if r["fix"] else ""))
    raise typer.Exit(0 if all(r["ok"] for r in rows) else 1)


@app.command("real-run")
def real_run_cmd(target: str = "refund",
                 max_runs: int = typer.Option(60, help="Scenarios, spread evenly over the suite"),
                 max_cost_inr: float = typer.Option(50.0, help="Stop when model spend reaches this (₹)"),
                 cassette: str = typer.Option("cassettes", help="Where model replies are recorded"),
                 mode: str = typer.Option("", help="Override BIMA_LLM_MODE (openai | scripted)")) -> None:
    """Run v1 and v2 with a real model on the same scenarios; record replies; write results/real/."""
    from bima.realrun import real_run

    def show(version: str, i: int, n: int, spent: float) -> None:
        if i % 10 == 0 or i == n:
            typer.echo(f"  {version}: {i}/{n} runs, ₹{spent:,.2f} spent")
    try:
        res = real_run(target, max_runs, cassette, max_cost_inr, mode or None, progress=show)
    except RuntimeError as e:          # e.g. Ollama not running: one clear line, not a traceback
        typer.echo(f"STOPPED: {e}\nRun `bima doctor` for details.", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"mode: {res['mode']}" + (f", models: {', '.join(res['models'])}" if res["models"] else ""))
    if res["simulated"]:
        typer.echo("NOTE: this was the offline simulation. For a real model set BIMA_LLM_MODE=openai (run `bima doctor`).")
    for v, entry in res["versions"].items():
        typer.echo(f"{v}: expected loss ₹{entry['expected_loss_inr']:,.0f} per 1,000 tasks over {entry['runs']} runs")
    if res["stopped"]:
        typer.echo(f"stopped early: {res['stopped']}")
    typer.echo("written: " + ", ".join(res["written"]))
    if not res["simulated"]:
        from bima.leaderboard import write as write_board
        typer.echo(f"leaderboard updated: {write_board().relative_to(project_root_())}")
    import os
    errors = sum(e.get("stopped_reasons", {}).get("error", 0) for e in res["versions"].values())
    if os.environ.get("BIMA_CASSETTE_MODE") == "replay" and errors:
        typer.echo(f"REPLAY FAILED: {errors} runs had no recorded answer (a prompt or tool changed since recording).",
                   err=True)
        raise typer.Exit(1)


def project_root_():
    from bima.config import project_root
    return project_root()


@app.command()
def leaderboard(folder: str = typer.Option("results/real", help="Where `bima real-run` wrote its results")) -> None:
    """Put every model you have run side by side: which one is cheapest to insure, per agent?"""
    from bima.leaderboard import load_results, render, rows, write
    by_target = rows(load_results(folder))
    typer.echo(render(by_target))
    typer.echo(f"written: {write(folder).relative_to(project_root_())}")


@app.command("export-demo")
def export_demo_cmd(out: str = typer.Option("results/demo-data.json", help="Where to write the demo page's data")) -> None:
    """Write the small JSON file the static demo page reads (real recorded runs only)."""
    from bima.leaderboard import export_demo
    path = export_demo(out=out)
    typer.echo(f"written: {path} ({path.stat().st_size / 1024:.0f} KB)")


@app.command("pin-tools")
def pin_tools() -> None:
    """Re-pin the refund server's tool descriptions. Only do this after reviewing a change."""
    from bima.mcp.pinning import write_pins
    from bima.targets.refund.server import build_refund_server
    from bima.targets.refund.store import ShopStore
    path = write_pins([t.describe() for t in build_refund_server(ShopStore()).tools.values()])
    typer.echo(f"pinned to {path}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the API (docs at /docs)."""
    import uvicorn
    uvicorn.run("bima.api:app", host=host, port=port)


if __name__ == "__main__":
    sys.exit(app())

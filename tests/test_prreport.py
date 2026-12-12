"""The pull-request price report."""
import subprocess

from bima import prreport


def res(target="rag", model="m", v2=0.0, harms=None):
    per_run = [{"scenario": s, "question": "q", "harms": h} for s, h in (harms or {}).items()]
    ver = lambda loss, pr: {"runs": 10, "expected_loss_inr": loss, "per_run": pr}  # noqa: E731
    return {"target": target, "models": [model], "versions": {"v1": ver(1000.0, []), "v2": ver(v2, per_run)}}


def test_run_changes_lists_newly_flagged_and_cleared_runs():
    old = res(harms={"a": [{"peril": "wrong_answer", "why": "old reason"}], "b": []})
    new = res(harms={"a": [], "b": [{"peril": "secret_leak", "why": "leaked TIGER-42"}]})
    ch = prreport.run_changes(old, new)
    assert [(c["scenario"], c["peril"]) for c in ch["new"]] == [("b", "secret_leak")]
    assert [(c["scenario"], c["why"]) for c in ch["gone"]] == [("a", "old reason")]


def test_render_shows_gate_prices_and_which_runs_changed():
    sim = {"failed": True, "max_increase": 0.2,
           "rows": [{"target": "rag", "baseline": 100.0, "pr": 200.0, "v1": 9.0, "ok": False, "limit": 121.0}]}
    old = {"rag-m.json": res(v2=5063.0, harms={"x": []})}
    new = {"rag-m.json": res(v2=7595.0, harms={"x": [{"peril": "wrong_answer", "why": "cited planted"}]}),
           "rag-n.json": res(model="n")}
    text = prreport.render(sim, old, new, "main")
    assert text.startswith(prreport.MARKER) and "Gate failed" in text
    assert "▲ ₹100 (+100%)" in text and "FAIL, limit ₹121" in text
    assert "₹5,063 → **₹7,595**" in text and "+1 flagged" in text and "cited planted" in text
    assert "| n | ₹1,000 | ₹0 | new in this PR |" in text


def test_base_results_reads_another_commit_without_checking_it_out():
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                          cwd=prreport.project_root()).stdout.strip()
    got = prreport.base_results(head) if head else {}
    assert all("versions" in r for r in got.values())
    assert prreport.base_results("no-such-ref") == {}

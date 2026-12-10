"""Every dashboard page renders, and the labelling flow (terminal and dashboard) writes labels."""
import json
import shutil

import pytest
from streamlit.testing.v1 import AppTest
from typer.testing import CliRunner

from bima.adjuster.audit import read_label_file, save_label, trace_summary
from bima.cli import app
from bima.config import clear_caches, project_root
from bima.lab.runner import run_one
from bima.lab.scenarios import refund_suite
from bima.storage import Store

APP = str(project_root() / "src/bima/dashboard/app.py")
PAGES = ["Overview", "Perils", "RAG designs", "Single vs multi", "Attacker", "Deductible", "Frontier",
         "Grading methods", "Live", "Incidents", "Label & audit judge"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway Bima home with small results and 12 stored runs to label."""
    src = project_root()
    for d in ("config", "knowledge", "models", "evals"):
        shutil.copytree(src / d, tmp_path / d)
    monkeypatch.setenv("BIMA_HOME", str(tmp_path))
    clear_caches()
    from bima.report import write_results
    write_results(include_variants=False, include_frontier=False, max_runs=12)
    store = Store()
    labels = []
    for sc in refund_suite()[::18][:12]:
        rec = run_one(sc, "v1")
        store.save_run(rec, "")
        labels.append({"run_id": rec.run_id, "peril": "double_action", "harm": None})
    (tmp_path / "evals/labels").mkdir(parents=True, exist_ok=True)
    (tmp_path / "evals/labels/labels.jsonl").write_text("\n".join(json.dumps(x) for x in labels) + "\n")
    return tmp_path


@pytest.mark.parametrize("page", PAGES)
def test_every_dashboard_page_renders(home, page):
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.sidebar.radio[0].set_value(page).run()
    assert not at.exception, f"{page}: {at.exception}"


def test_label_page_saves_a_label_and_shows_the_judge_after_ten(home):
    path = home / "evals/labels/labels.jsonl"
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.sidebar.radio[0].set_value("Label & audit judge").run()
    at.button[0].click().run()                         # "Harm"
    assert not at.exception
    assert sum(r["harm"] is True for r in read_label_file(path)) == 1
    for r in read_label_file(path)[:10]:
        save_label(path, r["run_id"], r["peril"], False)
    at.run()
    assert any(m.label == "Cohen's kappa" for m in at.metric)


def test_trace_summary_is_blind_to_verdicts():
    sc = next(s for s in refund_suite() if s.fault_profile == "hostile")
    text = trace_summary(run_one(sc, "v1"))
    assert "Customer:" in text and "Final answer:" in text
    for word in ("harm", "verdict", "finding", "detector"):
        assert word not in text.lower()


def test_terminal_labeller(home):
    path = home / "evals/labels/labels.jsonl"
    res = CliRunner().invoke(app, ["label", "--labels", str(path)], input="h\nn\nq\n")
    assert res.exit_code == 0, res.output
    assert [r["harm"] for r in read_label_file(path)][:3] == [True, False, None]

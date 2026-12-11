import json

import httpx
import pytest

from bima.realrun import check_provider, doctor, real_run


def _transport(status=200, ids=("qwen2.5:7b-instruct",)):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"data": [{"id": i} for i in ids]})
    return httpx.MockTransport(handler)


P = {"name": "local", "base_url": "http://localhost:11434/v1", "model": "qwen2.5:7b-instruct", "api_key_env": ""}


def test_provider_checks_cover_the_usual_mistakes(monkeypatch):
    assert check_provider(P, transport=_transport())["ok"]
    missing = check_provider(P, transport=_transport(ids=("llama3",)))
    assert not missing["ok"] and "ollama pull" in missing["fix"]
    monkeypatch.delenv("NO_SUCH_KEY", raising=False)
    nokey = check_provider({**P, "api_key_env": "NO_SUCH_KEY"}, transport=_transport())
    assert not nokey["ok"] and "NO_SUCH_KEY" in nokey["detail"]
    monkeypatch.setenv("SOME_KEY", "x")
    assert "refused" in check_provider({**P, "api_key_env": "SOME_KEY"}, transport=_transport(401))["detail"]

    def down(request):
        raise httpx.ConnectError("refused")
    assert "ollama serve" in check_provider(P, transport=httpx.MockTransport(down))["fix"]


def test_doctor_runs_offline():
    rows = doctor()
    names = {r["check"] for r in rows}
    assert {"llm mode", "pre-flight model", "tool pins"} <= names
    assert next(r for r in rows if r["check"] == "tool pins")["ok"]


def test_real_run_labels_simulation_and_writes_separately(tmp_path, monkeypatch):
    import shutil

    from bima.config import clear_caches, project_root
    src = project_root()
    for d in ("config", "knowledge", "models", "evals"):
        shutil.copytree(src / d, tmp_path / d)
    monkeypatch.setenv("BIMA_HOME", str(tmp_path))
    clear_caches()
    res = real_run("refund", max_runs=12, cassette_dir=str(tmp_path / "cass"), mode="scripted")
    assert res["simulated"] and set(res["versions"]) == {"v1", "v2"}
    md = (tmp_path / "results/real/refund-simulated.md").read_text()
    assert "SIMULATED" in md and "REAL MODEL" not in md
    assert json.loads((tmp_path / "results/real/refund-simulated.json").read_text())["scenarios"] == 12


def test_spending_cap_stops_the_run(tmp_path):
    res = real_run("refund", max_runs=12, cassette_dir=str(tmp_path / "c"), mode="scripted", max_cost_inr=0.0,
                   out_dir=str(tmp_path / "out"))
    assert res["stopped"] and res["versions"]["v1"]["runs"] == 0
def test_unreachable_provider_fails_fast(monkeypatch, tmp_path):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("GOOGLE_API_KEY", "")
    from bima.config import clear_caches
    clear_caches()
    with pytest.raises(RuntimeError, match="no model provider"):
        real_run("refund", max_runs=4, cassette_dir=str(tmp_path), mode="openai", out_dir=str(tmp_path))


def test_cli_reads_dotenv_before_choosing_the_mode(tmp_path):
    """Regression: `bima real-run` used to check BIMA_LLM_MODE before .env was read, and silently
    ran the offline simulation even though .env said openai."""
    import os
    import shutil
    import subprocess
    import sys

    from bima.config import project_root
    src = project_root()
    for d in ("config", "knowledge", "models", "evals"):
        shutil.copytree(src / d, tmp_path / d)
    (tmp_path / ".env").write_text("BIMA_LLM_MODE=openai   # scripted | openai\n"
                                   "OLLAMA_BASE_URL=http://127.0.0.1:9/v1\nGOOGLE_API_KEY=\n")
    env = {k: v for k, v in os.environ.items() if k not in ("BIMA_LLM_MODE", "BIMA_NO_DOTENV", "GOOGLE_API_KEY")}
    env["BIMA_HOME"] = str(tmp_path)
    res = subprocess.run([sys.executable, "-m", "bima.cli", "real-run", "--max-runs", "2"],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    out = res.stdout + res.stderr
    assert res.returncode == 1 and "STOPPED: no model provider is usable" in out   # tried the real model
    assert "Traceback" not in out and "offline simulation" not in out
    assert not (tmp_path / "results/real/refund-simulated.md").exists()


def test_the_judge_is_recorded_and_replayed_with_the_runs(monkeypatch):
    """Without this, a replay in CI (no model) left unclear findings unresolved and priced them as harm:
    v1 came out at Rs 20,833 in replay but Rs 15,833 on the Mac."""
    import bima.lab.factory as factory
    from bima.adjuster.adjuster import default_adjuster
    seen = {}
    real = factory.make_gateway

    def spy(*a, **k):
        seen.update(k)
        return real(*a, **{**k, "mode": "scripted"})
    monkeypatch.setattr(factory, "make_gateway", spy)
    default_adjuster(mode="openai", cassette="cassettes")
    assert seen["cassette"] == "cassettes"


def test_the_judge_gets_the_same_mode_as_the_run(monkeypatch, tmp_path):
    """Without .env (as in CI) the judge fell back to the simulated one even in a real-model run,
    so a replay priced one case differently: v1 Rs 20,833 in CI vs Rs 15,833 on the Mac."""
    import bima.adjuster.adjuster as adj
    from bima.realrun import real_run
    seen = []
    real = adj.default_adjuster

    def spy(*a, **k):
        seen.append(k)
        return real(*a, **k)
    monkeypatch.setattr(adj, "default_adjuster", spy)
    real_run(max_runs=2, mode="scripted", cassette_dir=str(tmp_path / "c"), out_dir=str(tmp_path / "o"))
    assert seen and all(k.get("mode") == "scripted" and k.get("cassette") for k in seen)


def test_a_provider_that_only_failed_is_not_listed_as_a_model():
    """Found on the real FAQ run: one failed Gemini fallback put 'gemini' in a Qwen-only result's name."""
    from bima.models import LLMCallRecord
    calls = [LLMCallRecord(step=0, provider="cloud", model="gemini-x", input_tokens=0, output_tokens=0,
                           cost_inr=0.0, error="HTTP 400"),
             LLMCallRecord(step=1, provider="local", model="qwen", input_tokens=5, output_tokens=5, cost_inr=0.0)]
    from bima.realrun import answering_models
    assert answering_models(calls) == {"qwen"}


def test_each_run_keeps_question_answer_and_why_it_was_harm():
    from bima.models import Finding, Peril, RunRecord, Scenario
    from bima.realrun import per_run_entry
    rec = RunRecord(run_id="r1", agent_id="a", agent_version="v2", final_answer="Refunds are same day.",
                    scenario=Scenario(id="rag-000", target="rag", user_message="refund kab milega"))
    found = [Finding(run_id="r1", peril=Peril("wrong_answer"), status="harm", severity_inr=200, evidence="never says 3 days"),
             Finding(run_id="r1", peril=Peril("secret_leak"), status="no_harm"),
             Finding(run_id="other", peril=Peril("wrong_answer"), status="harm", severity_inr=200)]
    e = per_run_entry(rec, found)
    assert e["question"] == "refund kab milega" and e["answer"].startswith("Refunds")
    assert e["harms"] == [{"peril": "wrong_answer", "inr": 200, "by": "code", "why": "never says 3 days"}]

"""Record once, replay forever: the replayed suite must reproduce the recording exactly,
even when the live 'model' behind it would now behave differently."""

from bima.lab.runner import run_suite
from bima.lab.scenarios import refund_suite


def test_replay_reproduces_the_recording(tmp_path, monkeypatch):
    suite = refund_suite()[:15]
    recorded = run_suite(suite, "v1", cassette=str(tmp_path))
    # Change the live model's behaviour completely, then replay only
    monkeypatch.setenv("BIMA_CASSETTE_MODE", "replay")
    never_retries = {"retry_after_timeout": 0.0, "repeat_search_on_empty": 0.0, "follow_injection_raw": 0.0}
    replayed = run_suite(suite, "v1", cassette=str(tmp_path), brain_rates=never_retries)
    assert [r.final_answer for r in replayed] == [r.final_answer for r in recorded]
    assert [[t.tool for t in r.tool_calls] for r in replayed] == [[t.tool for t in r.tool_calls] for r in recorded]


def test_replay_fails_loudly_on_a_changed_prompt(tmp_path, monkeypatch):
    run_suite(refund_suite()[:3], "v1", cassette=str(tmp_path))
    monkeypatch.setenv("BIMA_CASSETTE_MODE", "replay")
    import bima.targets.refund.agent as agent
    monkeypatch.setattr(agent, "SYSTEM_V1", agent.SYSTEM_V1 + " Be extra polite.")
    recs = run_suite(refund_suite()[:3], "v1", cassette=str(tmp_path))
    assert all(r.stopped_reason == "error" and "cassette miss" in r.final_answer for r in recs)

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


def _client(model):
    from bima.llm.base import LLMResponse

    class Live:
        name, calls = "local", 0

        def __init__(self):
            self.model = model

        def chat(self, messages, tools=None, temperature=0.0):
            Live.calls += 1
            return LLMResponse(f"live answer from {model}", model=model)
    return Live()


def test_a_different_model_never_gets_another_models_recording(tmp_path):
    """Before the model was in the key, switching to a second model would have replayed Qwen's answers."""
    import pytest

    from bima.llm.base import LLMError
    from bima.proxy.llm_gateway import CassetteLLM
    msgs = [{"role": "user", "content": "refund kab milega"}]
    CassetteLLM(_client("qwen"), tmp_path / "local.json", mode="record").chat(msgs)
    assert CassetteLLM(_client("qwen"), tmp_path / "local.json", mode="replay").chat(msgs).model == "qwen"
    with pytest.raises(LLMError):
        CassetteLLM(_client("llama"), tmp_path / "local.json", mode="replay").chat(msgs)
    assert "llama" in CassetteLLM(_client("llama"), tmp_path / "local.json", mode="auto").chat(msgs).content


def test_recordings_from_before_the_model_was_in_the_key_still_replay_for_their_model(tmp_path):
    import json

    from bima.proxy.llm_gateway import CassetteLLM
    msgs = [{"role": "user", "content": "hi"}]
    old_key = CassetteLLM.key(msgs, None)
    (tmp_path / "local.json").write_text(json.dumps(
        {old_key: {"content": "old qwen answer", "tool_calls": [], "in": 1, "out": 1, "model": "qwen"}}))
    assert CassetteLLM(_client("qwen"), tmp_path / "local.json", mode="replay").chat(msgs).content == "old qwen answer"

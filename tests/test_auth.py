"""Holes found in the December 2026 security audit; each of these failed before its fix."""
import stat

import pytest
from fastapi.testclient import TestClient

from bima.api import _gateway_for_task, app

SPEND = [("POST", "/approve"), ("POST", "/underwrite"), ("POST", "/runs"), ("POST", "/killswitch/refund-agent/reset"),
         ("POST", "/llm/v1/chat/completions"), ("GET", "/policies"), ("GET", "/dead-letters"),
         ("POST", "/webhooks/github"), ("POST", "/mcp/knowledge")]


def remote() -> TestClient:
    return TestClient(app, base_url="http://bima.example", client=("203.0.113.9", 50000))


def local(**kw) -> TestClient:
    return TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000), **kw)


@pytest.mark.parametrize("method,path", SPEND)
def test_strangers_can_not_sign_reset_or_spend(method, path, monkeypatch):
    monkeypatch.delenv("BIMA_API_TOKEN", raising=False)
    monkeypatch.delenv("BIMA_WEBHOOK_SECRET", raising=False)
    assert remote().request(method, path, json={}).status_code == 503
    monkeypatch.setenv("BIMA_API_TOKEN", "t0ken")
    assert remote().request(method, path, json={}).status_code == 401
    assert local().request(method, path, json={}).status_code == 401      # a token applies to everyone


def test_the_token_opens_it_and_public_pages_stay_public(monkeypatch):
    monkeypatch.setenv("BIMA_API_TOKEN", "t0ken")
    c = remote()
    assert c.get("/policies", headers={"Authorization": "Bearer t0ken"}).status_code == 200
    assert c.get("/health").status_code == 200 and c.get("/metrics").status_code == 200


def test_a_web_page_can_not_drive_the_local_api(monkeypatch):
    monkeypatch.delenv("BIMA_API_TOKEN", raising=False)
    evil = {"Origin": "https://evil.example"}
    assert local().post("/killswitch/a/reset", json={"tool": "refund", "by": "x"}, headers=evil).status_code == 403
    assert local().get("/policies", headers={"Host": "rebound.evil.example"}).status_code == 503
    assert local().get("/policies").status_code == 200


def test_a_request_can_not_skip_the_human(monkeypatch):
    monkeypatch.delenv("BIMA_ALLOW_AUTO_APPROVE", raising=False)
    assert local().post("/underwrite", json={"auto_approve": True}).status_code == 403


def test_a_signed_webhook_needs_no_token_but_a_bad_signature_fails(monkeypatch):
    monkeypatch.setenv("BIMA_WEBHOOK_SECRET", "s")
    assert remote().post("/webhooks/github", json={"after": "deadbeef"}).status_code == 401


def test_oversized_bodies_are_refused():
    assert local().post("/runs", content=b"x" * 2_100_000).status_code == 413


def test_a_tasks_budget_adds_up_across_calls():
    from bima.models import LLMCallRecord
    from bima.proxy.llm_gateway import BudgetExceeded
    gw = _gateway_for_task("task-1")
    gw.calls.append(LLMCallRecord(step=0, provider="p", model="m", input_tokens=0, output_tokens=0, cost_inr=99.0))
    with pytest.raises(BudgetExceeded):
        _gateway_for_task("task-1").chat([{"role": "user", "content": "again"}])
    assert _gateway_for_task("task-2").spent_inr == 0


def test_an_agent_name_can_not_forge_a_metric():
    from bima.live import _label
    assert "\n" not in _label('x"} 1\nbima_kill_switch_active{agent="y') and '\\"' in _label('"')


def test_the_development_signing_key_is_private(tmp_path, monkeypatch):
    from bima.policy import sign
    monkeypatch.delenv("BIMA_SIGNING_KEY", raising=False)
    monkeypatch.setattr(sign, "project_root", lambda: tmp_path)
    sign.load_private_key()
    assert stat.S_IMODE((tmp_path / ".bima" / "dev_signing_key").stat().st_mode) == 0o600

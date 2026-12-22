from fastapi.testclient import TestClient

from bima.lab.runner import run_one
from bima.lab.scenarios import refund_suite


def test_live_run_fires_kill_switch_and_updates_metrics():
    from bima.api import app
    c = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    sc = next(s for s in refund_suite() if s.fault_profile == "hostile" and s.expected.get("intent") == "refund")
    # find a v1 run that double-refunds, then send it in as a "production" run
    rec = None
    for seed in range(1, 40):
        r = run_one(sc.model_copy(update={"seed": seed}), "v1")
        if len(r.state_after.get("refunds", [])) >= 2:
            rec = r
            break
    assert rec is not None
    out = c.post("/runs", json=rec.model_dump(mode="json")).json()
    assert "refund" in out["kill_switch_fired"] and out["live_expected_loss_inr"] > 0
    assert c.get("/killswitch/refund-agent").json()["disabled_tools"] == ["refund"]
    m = c.get("/metrics").text
    assert 'bima_kill_switch_active{agent="refund-agent",tool="refund"} 1' in m
    assert 'version="live"' in m
    assert c.post("/killswitch/refund-agent/reset", json={"tool": "refund", "by": "aman"}).json()["reset"]
    assert c.get("/killswitch/refund-agent").json()["disabled_tools"] == []

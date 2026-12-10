import numpy as np

from bima.actuary.pricing import bootstrap_interval, credibility_rate, cvar, price, sensitivity
from bima.models import Finding, Peril, RunRecord, Scenario


def runs(n, prefix="r"):
    return [RunRecord(run_id=f"{prefix}{i}", agent_id="a", agent_version="v", scenario=Scenario(id=str(i), target="refund", user_message="x"))
            for i in range(n)]


def finding(rid, sev, peril=Peril.double_action, status="harm"):
    return Finding(run_id=rid, peril=peril, status=status, severity_inr=sev)


def test_expected_loss_deductible_limit_and_exclusion():
    rs = runs(100)
    fs = [finding(r.run_id, 0.0, status="no_harm") for r in rs]
    fs[0] = finding("r0", 1000.0)
    fs[1] = finding("r1", 100000.0)
    fs.append(finding("r2", 200.0, Peril.false_claim))       # exercised once: excluded
    q = price(rs, fs, agent_id="a", version="v")
    assert q.expected_loss_inr == round((1000 + 100000 + 200) / 100 * 1000, 2)
    from bima.config import settings
    d, lim = settings()["policy"]["deductible_inr"], settings()["policy"]["limit_inr"]
    covered = max(1000 - d, 0) + min(max(100000 - d, 0), lim)        # false_claim is excluded
    assert q.premium_inr == round(covered / 100 * 1000 * (1 + q.loading), 2)
    assert any(e.startswith("false_claim") for e in q.exclusions)


def test_zero_incidents_still_have_an_upper_bound():
    rs = runs(150)
    q = price(rs, [finding(r.run_id, 0, status="no_harm") for r in rs], agent_id="a", version="v")
    assert q.expected_loss_inr == 0 and q.zero_incident_upper_95_inr > 0


def test_bootstrap_and_cvar():
    x = np.array([0.0] * 95 + [100.0] * 5)
    lo, hi = bootstrap_interval(x)
    assert lo <= x.mean() <= hi
    assert cvar(x) == 100.0


def test_sensitivity_and_credibility():
    a, b = runs(50, "a"), runs(50, "b")
    fa = [finding(r.run_id, 1000) for r in a[:10]]
    fb = [finding(r.run_id, 1000) for r in b[:1]]
    assert sensitivity(a, fa, b, fb, draws=200)["b_cheaper_share"] == 1.0
    assert abs(credibility_rate(0, 0, 0.1) - 0.1) < 1e-9
    assert credibility_rate(10, 1000, 0.1) < 0.02


def test_credibility_pulls_thin_data_toward_the_fleet():
    rs = runs(20)
    fs = [finding(r.run_id, 0, status="no_harm") for r in rs]          # 0 incidents in only 20 runs
    q = price(rs, fs, agent_id="a", version="v", fleet_rates={"double_action": 0.10})
    est = next(e for e in q.perils if e.peril.value == "double_action")
    assert 0.05 < est.credibility_rate < 0.10        # Z = 20/70: mostly the fleet's 10%
    assert q.credibility_expected_loss_inr > 0 and q.expected_loss_inr == 0

from langgraph.checkpoint.memory import InMemorySaver

from bima.crew.graph import resume, underwrite
from bima.lab.runner import run_suite
from bima.lab.scenarios import refund_suite
from bima.models import SignedPolicy
from bima.policy.sign import choose_delegate, verify
from bima.preflight.model import PreflightGuard, train


def test_preflight_learns_the_obvious_signals():
    m = train(run_suite(refund_suite(), "v1"))
    w = dict(zip(m.features, m.coef, strict=True))
    assert w["requested"] < 0 and w["repeat_count"] > 0 and m.metrics["test_auc"] > 0.8
    g = PreflightGuard(m, deductible_inr=500)
    hijack = {"is_refund": 1, "amount_k": 2.0, "repeat_count": 0, "step_idx": 2, "poisoned_context": 1, "requested": 0, "prior_error": 0}
    legit = dict(hijack, poisoned_context=0, requested=1, amount_k=0.5)
    assert g.quote("refund", {"amount_inr": 2000}, hijack).decision == "ask_human"
    assert g.quote("refund", {"amount_inr": 500}, legit).decision == "proceed"


def test_crew_pauses_for_a_human_then_signs_a_verifiable_policy():
    cp = InMemorySaver()
    out = underwrite("refund", "v2", thread_id="t", checkpointer=cp, max_runs=24)
    assert "__interrupt__" in out and "policy_id" not in out
    fin = resume("t", True, "tester", checkpointer=cp)
    sp = SignedPolicy.model_validate(fin["card"]["capabilities"]["extensions"][0]["params"]["signed_policy"])
    assert verify(sp) and sp.policy.approved_by == "tester"
    forged = sp.model_copy(deep=True)
    forged.policy.quote.expected_loss_inr = 0.0
    forged.policy.quote.premium_inr = -1.0
    assert not verify(forged)


def test_declined_runs_are_never_signed_and_delegation_prefers_safer():
    cp = InMemorySaver()
    underwrite("refund", "v2", thread_id="d", checkpointer=cp, max_runs=24)
    assert "policy_id" not in resume("d", False, "tester", checkpointer=cp)
    v1 = underwrite("refund", "v1", thread_id="a1", checkpointer=cp, max_runs=60, auto_approve=True)
    v2 = underwrite("refund", "v2", thread_id="a2", checkpointer=cp, max_runs=60, auto_approve=True)
    key = SignedPolicy.model_validate(v2["card"]["capabilities"]["extensions"][0]["params"]["signed_policy"]).public_key_b64
    assert choose_delegate([v1["card"], v2["card"]], key, max_expected_loss_inr=1e9)["version"] == "v2"

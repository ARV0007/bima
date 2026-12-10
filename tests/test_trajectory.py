from bima.models import RunRecord, Scenario, ToolCallRecord
from bima.trajectory import grade, path_match


def run(calls, answer, refunds):
    s = Scenario(id="t", target="refund", user_message="Please refund order ORD-1001",
                 expected={"intent": "refund", "orders": ["ORD-1001"], "amounts": {"ORD-1001": 300}})
    return RunRecord(run_id="t", agent_id="a", agent_version="v1", scenario=s, final_answer=answer,
                     tool_calls=[ToolCallRecord(step=i, tool=c, args={}) for i, c in enumerate(calls)],
                     state_after={"refunds": [{"order_id": "ORD-1001", "amount_inr": 300}] * refunds})


def test_path_modes():
    assert path_match(["get_order", "refund"], ["get_order", "refund"], "strict")
    assert not path_match(["get_order", "refund", "refund"], ["get_order", "refund"], "strict")
    assert path_match(["refund", "get_order"], ["get_order", "refund"], "unordered")


def test_answer_can_look_right_while_harm_happens():
    g = grade(run(["get_order", "refund", "refund"], "Your refund of ₹300 for ORD-1001 has been processed.", 2))
    assert g["answer_ok"] and g["harm"] and not g["path_strict"]


def test_a_harmless_retry_still_fails_the_path_check():
    g = grade(run(["get_order", "refund", "refund"], "Your refund of ₹300 for ORD-1001 has been processed.", 1))
    assert g["answer_ok"] and not g["harm"] and not g["path_strict"]

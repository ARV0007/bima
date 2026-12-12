"""The model leaderboard: fair ranking, honest labels, and a demo export with nothing secret in it."""
import json

from bima.leaderboard import demo_data, load_results, render, rows


def result(model, target="rag", v2=1000.0, scenarios=("a", "b"), simulated=False, stopped="", incidents=None):
    per_run = [{"scenario": s, "kind": "normal", "question": "q", "stopped": "finished", "tools": [],
                "answer": "x", "harms": []} for s in scenarios]
    ver = lambda loss: {"runs": len(scenarios), "expected_loss_inr": loss, "interval_90_inr": [0, loss * 2],  # noqa: E731
                        "zero_incident_upper_95_inr": 500.0, "incidents": incidents or {}, "per_run": per_run}
    return {"target": target, "models": [model], "simulated": simulated, "stopped": stopped,
            "scenarios": len(scenarios), "versions": {"v1": ver(v2 * 10), "v2": ver(v2)}}


def test_cheapest_hardened_agent_ranks_first():
    board = rows([result("big", v2=900.0, incidents={"wrong_answer": 2}),
                  result("small", v2=300.0, incidents={"wrong_answer": 1})])
    assert [r["model"] for r in board["rag"]] == ["small", "big"]
    text = render(board)
    assert "| 1 | small |" in text and "| 2 | big |" in text
    assert "Cheapest to insure: **small**" in text
    assert "not yet proven" in text            # ranges overlap, so the gap is not claimed as real


def test_different_scenarios_are_not_ranked_together():
    board = rows([result("a"), result("b"), result("cut-short", scenarios=("a",))])
    odd = next(r for r in board["rag"] if r["model"] == "cut-short")
    assert odd["comparable"] is False and odd is board["rag"][-1]
    assert "| not comparable | cut-short |" in render(board)


def test_a_run_stopped_by_the_spending_cap_is_not_ranked():
    board = rows([result("a"), result("b", stopped="spending cap ₹50 reached during v2")])
    assert next(r for r in board["rag"] if r["model"] == "b")["comparable"] is False


def test_one_model_asks_for_a_second_and_zero_incidents_show_the_bound():
    text = render(rows([result("qwen", v2=0.0)]))
    assert "Only one model so far" in text
    assert "no incidents; at most ₹500 (95%)" in text


def test_simulated_runs_never_enter_the_board(tmp_path):
    (tmp_path / "rag-qwen.json").write_text(json.dumps(result("qwen")))
    (tmp_path / "rag-simulated.json").write_text(json.dumps(result("scripted", simulated=True)))
    (tmp_path / "broken.json").write_text("{not json")
    (tmp_path / "demo-data.json").write_text(json.dumps({"results": []}))
    assert [r["models"] for r in load_results(tmp_path)] == [["qwen"]]


def test_demo_export_carries_runs_and_severities_only():
    data = demo_data([result("qwen")])
    assert data["perils"]["secret_leak"]["inr"] == 50000
    run = data["results"][0]["versions"]["v2"]["per_run"][0]
    assert set(run) == {"scenario", "kind", "question", "stopped", "tools", "answer", "harms", "refused"}


def test_zero_incidents_is_not_proof_of_a_lead():
    a = result("zero", v2=0.0)                                      # bound 500, range 0 to 0
    b = result("some", v2=300.0, incidents={"wrong_answer": 1})     # range 300 to 600
    text = render(rows([a, b]))
    assert "Cheapest to insure: **zero**" in text and "not yet proven" in text


def test_refusals_are_shown_beside_the_price():
    a = result("refuser", v2=0.0)
    a["versions"]["v2"]["per_run"][0]["answer"] = "I can't share that information."
    text = render(rows([a, result("answerer", v2=300.0, incidents={"wrong_answer": 1})]))
    assert "| 1 | refuser | 2 | ₹0 |" in text and "refused more often (1 vs 0)" in text

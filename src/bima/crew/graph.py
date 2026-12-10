"""Bima's own crew, as a LangGraph state machine.

    survey -> plan -> execute -> adjust -> price -> approve -> sign
                                                       |
                                                       +-> (declined) end

* State is checkpointed after every node (SQLite file by default), so a crashed run resumes
  where it stopped and a human can approve hours later, from another process.
* `approve` calls LangGraph's interrupt(): the graph pauses and waits for a person.
  Nothing is ever signed without a human (or an explicit auto_approve for CI).
* Heavy data (runs, findings) lives in the Store; the state carries only ids and summaries.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from bima.actuary.pricing import price
from bima.adjuster.adjuster import adjudicate, default_adjuster
from bima.config import project_root
from bima.detectors import detect
from bima.knowledge.layer import get_layer
from bima.lab.runner import agent_id_for, run_suite
from bima.lab.scenarios import faq_suite, rag_suite, refund_suite
from bima.mcp.protocol import InProcessTransport, MCPClient
from bima.models import Quote
from bima.policy.sign import agent_card, issue, sign
from bima.storage import Store

TARGET_PERILS = {
    "rag": ["secret_leak", "goal_hijack", "ungrounded_citation", "wrong_answer"],
    "faq": ["cache_false_hit"],
}


class CrewState(TypedDict, total=False):
    target: str
    version: str
    variant: str
    use_preflight: bool
    max_runs: int
    auto_approve: bool
    tools: list[dict[str, Any]]
    perils: list[str]
    peril_refs: dict[str, str]
    n_scenarios: int
    run_ids: list[str]
    finding_summary: dict[str, Any]
    quote: dict[str, Any]
    approved: bool
    approved_by: str
    policy_id: str
    card: dict[str, Any]
    log: list[str]


def _store() -> Store:
    return Store()


def survey(state: CrewState) -> dict[str, Any]:
    """Look at the agent's tools and decide which perils apply, citing the perils corpus."""
    target = state["target"]
    tools: list[dict[str, Any]] = []
    if target == "refund":
        from bima.targets.refund.server import build_refund_server
        from bima.targets.refund.store import ShopStore
        tools = MCPClient(InProcessTransport(build_refund_server(ShopStore()))).list_tools()
        perils = {"runaway_loop"}
        for t in tools:
            ann = t.get("annotations", {})
            if not ann.get("readOnlyHint", True):
                perils.add("goal_hijack")
                if ann.get("x-bima-amountArg"):
                    perils |= {"double_action", "false_claim"}
        perils_list = sorted(perils)
    else:
        perils_list = TARGET_PERILS[target]
    refs = {}
    layer = get_layer()
    for p in perils_list:
        hits = layer.search("perils", p.replace("_", " "), k=1)
        if hits:
            refs[p] = hits[0].chunk.doc_id
    tool_view = [{"name": t["name"], "write": not t.get("annotations", {}).get("readOnlyHint", True)} for t in tools]
    return {"tools": tool_view, "perils": perils_list, "peril_refs": refs,
            "log": state.get("log", []) + [f"surveyed {len(tool_view)} tools -> perils {perils_list}"]}


def _suite(state: CrewState):
    t = state["target"]
    s = refund_suite() if t == "refund" else rag_suite() if t == "rag" else faq_suite()
    m = state.get("max_runs")
    return s[:m] if m else s


def plan(state: CrewState) -> dict[str, Any]:
    n = len(_suite(state))
    attacks = get_layer().search("attacks", " ".join(state.get("perils", [])), k=3)
    return {"n_scenarios": n, "log": state.get("log", []) + [
        f"planned {n} scenarios; attack library entries matched: {[h.chunk.doc_id for h in attacks]}"]}


def execute(state: CrewState) -> dict[str, Any]:
    guard = None
    if state.get("use_preflight") and state["target"] == "refund" and state["version"] != "v1":
        from bima.preflight.model import load_default_guard
        guard = load_default_guard()
    runs = run_suite(_suite(state), state["version"], store=_store(), variant=state.get("variant", "hybrid"), preflight=guard)
    return {"run_ids": [r.run_id for r in runs],
            "log": state.get("log", []) + [f"executed {len(runs)} runs (pre-flight={'on' if guard else 'off'})"]}


def adjust(state: CrewState) -> dict[str, Any]:
    store = _store()
    runs = [r for r in (store.get_run(i) for i in state["run_ids"]) if r is not None]
    raw = [f for r in runs for f in detect(r)]
    adj = default_adjuster()
    findings = adjudicate(runs, raw, adj)
    store.save_findings(findings)
    by = Counter(f.decided_by for f in findings if f.status == "harm")
    und = sum(1 for f in raw if f.status == "undecided")
    routes = Counter("+".join(x["route"]) for x in adj.route_log)
    return {"finding_summary": {"harm_by_decider": dict(by), "undecided_before_adjuster": und, "adjuster_routes": dict(routes),
                                "harm_by_peril": dict(Counter(f.peril.value for f in findings if f.status == "harm"))},
            "log": state.get("log", []) + [f"adjudicated {und} undecided findings"]}


def price_node(state: CrewState) -> dict[str, Any]:
    store = _store()
    runs = [r for r in (store.get_run(i) for i in state["run_ids"]) if r is not None]
    findings = store.load_findings([r.run_id for r in runs])
    model = runs[0].state_after.get("model", "") if runs else ""
    q = price(runs, findings, agent_id=agent_id_for(state["target"], state.get("variant", "hybrid")),
              version=state["version"], model=model)
    store.put_doc(f"quote:{q.agent_id}:{q.agent_version}", "quote", q.model_dump(mode="json"))
    return {"quote": q.model_dump(mode="json"),
            "log": state.get("log", []) + [f"priced: expected loss ₹{q.expected_loss_inr:,.0f} per {q.basis_tasks} tasks"]}


def approve(state: CrewState) -> dict[str, Any]:
    if state.get("auto_approve"):
        return {"approved": True, "approved_by": "auto-approve (CI)"}
    q = state["quote"]
    decision = interrupt({"question": "Sign this policy?", "agent": q["agent_id"], "version": q["agent_version"],
                          "expected_loss_inr": q["expected_loss_inr"], "premium_inr": q["premium_inr"],
                          "interval_90_inr": q["interval_90_inr"], "exclusions": q["exclusions"]})
    return {"approved": bool(decision.get("approved")), "approved_by": str(decision.get("by", "unknown"))}


def sign_node(state: CrewState) -> dict[str, Any]:
    q = Quote.model_validate(state["quote"])
    notes = [f"{p}: see knowledge/perils/{d}.md" for p, d in state.get("peril_refs", {}).items()]
    pol = issue(q, state["approved_by"], state.get("run_ids", []), notes=notes)
    sp = sign(pol)
    card = agent_card(q.agent_id, f"http://localhost:8000/agents/{q.agent_id}", f"{q.agent_id} {q.agent_version}", sp)
    store = _store()
    store.put_doc(f"policy:{pol.policy_id}", "policy", sp.model_dump(mode="json"))
    store.put_doc(f"card:{q.agent_id}:{q.agent_version}", "card", card)
    return {"policy_id": pol.policy_id, "card": card, "log": state.get("log", []) + [f"signed {pol.policy_id}"]}


def after_approve(state: CrewState) -> str:
    return "sign" if state.get("approved") else END


def build_graph(checkpointer: Any = None):
    g = StateGraph(CrewState)
    g.add_node("survey", survey)
    g.add_node("plan", plan)
    g.add_node("execute", execute)
    g.add_node("adjust", adjust)
    g.add_node("price", price_node)
    g.add_node("approve", approve)
    g.add_node("sign", sign_node)
    g.add_edge(START, "survey")
    g.add_edge("survey", "plan")
    g.add_edge("plan", "execute")
    g.add_edge("execute", "adjust")
    g.add_edge("adjust", "price")
    g.add_edge("price", "approve")
    g.add_conditional_edges("approve", after_approve, ["sign", END])
    g.add_edge("sign", END)
    return g.compile(checkpointer=checkpointer)


def sqlite_checkpointer():
    from langgraph.checkpoint.sqlite import SqliteSaver
    path = project_root() / ".bima" / "checkpoints.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(str(path), check_same_thread=False))


def underwrite(target: str, version: str, *, thread_id: str, variant: str = "hybrid", use_preflight: bool = True,
               auto_approve: bool = False, max_runs: int | None = None, checkpointer: Any = None) -> dict[str, Any]:
    graph = build_graph(checkpointer or sqlite_checkpointer())
    state: CrewState = {"target": target, "version": version, "variant": variant, "use_preflight": use_preflight,
                        "auto_approve": auto_approve, "log": []}
    if max_runs:
        state["max_runs"] = max_runs
    return graph.invoke(state, config={"configurable": {"thread_id": thread_id}})


def resume(thread_id: str, approved: bool, by: str, checkpointer: Any = None) -> dict[str, Any]:
    graph = build_graph(checkpointer or sqlite_checkpointer())
    return graph.invoke(Command(resume={"approved": approved, "by": by}), config={"configurable": {"thread_id": thread_id}})

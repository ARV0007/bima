"""Bima dashboard. Run:  streamlit run src/bima/dashboard/app.py   (after `bima demo`)

Pages:
  Overview    - v1 vs v2 expected loss per target, sensitivity, escalations
  Perils      - incidents per peril, v1 vs v2
  RAG designs - which retrieval design is cheapest to insure
  Frontier    - tokens vs expected loss vs handoffs per model
  Incidents   - browse every harmful run and read its full evidence
  Grading     - answer check vs path check vs state check on the same runs
  Live        - production runs scored through POST /runs, and tools switched off by a kill switch
  Label       - label cases yourself (blind to Bima's verdicts), then see how well the judge agrees
"""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from bima.config import project_root
from bima.storage import Store

st.set_page_config(page_title="Bima", layout="wide")
st.title("Bima: what does your agent cost when it's wrong?")

res_path = project_root() / "results" / "results.json"
if not res_path.exists():
    st.warning("No results yet. Run `bima demo` first.")
    st.stop()
res = json.loads(res_path.read_text())
if res.get("mode") == "scripted":
    st.info("Offline simulation mode: agents were driven by a rule-based stand-in for an LLM. "
            "These numbers show the pipeline, not a real model. Re-run with BIMA_LLM_MODE=openai for real numbers.")

page = st.sidebar.radio("Page", ["Overview", "Perils", "RAG designs", "Single vs multi", "Attacker", "Deductible",
                                 "Frontier", "Grading methods", "Live", "Incidents",
                                 "Label & audit judge"])

if page == "Overview":
    rows = []
    for c in res["compare"]:
        for v in ("v1", "v2"):
            q = c[v]
            rows.append({"target": c["target"], "version": v, "expected loss / 1,000 (₹)": q["expected_loss_inr"],
                         "90% low": q["interval_90_inr"][0], "90% high": q["interval_90_inr"][1],
                         "zero-incident bound (₹)": q.get("zero_incident_upper_95_inr", 0),
                         "premium (₹)": q["premium_inr"], "tokens (₹)": q["token_cost_per_basis_inr"],
                         "escalations": c["escalations"][v]})
    df = pd.DataFrame(rows)
    st.dataframe(df, width="stretch")
    st.bar_chart(df, x="target", y="expected loss / 1,000 (₹)", color="version", stack=False)
    st.caption("Sensitivity: share of 1,000 random severity draws (each peril scaled 0.5x to 2x) in which v2 stays cheaper: "
               + ", ".join(f"{c['target']} {c['sensitivity']['b_cheaper_share']:.0%}" for c in res["compare"]))

elif page == "Perils":
    rows = []
    for c in res["compare"]:
        for v in ("v1", "v2"):
            for p in c[v]["perils"]:
                rows.append({"target": c["target"], "version": v, "peril": p["peril"], "incidents": p["incidents"],
                             "rate": p["rate"], "runs": p["runs_exercised"], "expected loss (₹)": p["expected_loss_per_basis_inr"]})
    df = pd.DataFrame(rows)
    target = st.selectbox("Target", sorted(df["target"].unique()))
    sub = df[df.target == target]
    st.bar_chart(sub, x="peril", y="incidents", color="version", stack=False)
    st.dataframe(sub, width="stretch")

elif page == "RAG designs":
    if not res.get("rag_variants"):
        st.write("Not computed. Run `bima demo` without --skip-variants.")
    else:
        df = pd.DataFrame(res["rag_variants"])
        st.dataframe(df[["variant", "version", "expected_loss_inr", "wrong_answer_rate"]], width="stretch")
        st.bar_chart(df, x="variant", y="expected_loss_inr", color="version", stack=False)

elif page == "Single vs multi":
    if not res.get("architectures"):
        st.write("Not computed.")
    else:
        df = pd.DataFrame(res["architectures"]).drop(columns=["incidents"])
        st.dataframe(df, width="stretch")
        st.bar_chart(df, x="arch", y="expected_loss_inr", color="version", stack=False)

elif page == "Attacker":
    a = res.get("attacker")
    if not a:
        st.write("Not computed.")
    else:
        df = pd.DataFrame({"round": list(range(len(a["v1"]))), "v1": a["v1"], "v2": a["v2"]})
        st.line_chart(df, x="round", y=["v1", "v2"])
        st.caption("Share of injection attempts that got through, per mutation round (40 attempts each).")
        for d in a.get("discovered", []):
            st.markdown(f"**{d['id']}**: {d['title']}")
            st.code(d["payload"])

elif page == "Deductible":
    if not res.get("deductible_sweep"):
        st.write("Not computed.")
    else:
        df = pd.DataFrame(res["deductible_sweep"])
        st.dataframe(df, width="stretch")
        st.line_chart(df, x="deductible_inr", y=["escalations", "legit_actions_held"])

elif page == "Frontier":
    if not res.get("frontier"):
        st.write("Not computed.")
    else:
        df = pd.DataFrame(res["frontier"])
        st.dataframe(df, width="stretch")
        st.scatter_chart(df, x="token_cost_inr", y="expected_loss_inr", color="version")

elif page == "Grading methods":
    em = res.get("eval_methods")
    if not em:
        st.write("Not computed. Run `bima demo` without --skip-variants.")
    else:
        rows = [{"version": v, "answer check passes": e["answer_accuracy"], "path check passes": e["tool_call_accuracy"],
                 "no harm (state check)": e["harm_free_rate"], "answer OK but harm": e["answer_ok_but_harm"],
                 "path wrong but no harm": e["path_wrong_but_no_harm"]} for v, e in em.items()]
        df = pd.DataFrame(rows)
        st.dataframe(df, width="stretch")
        st.bar_chart(df.melt(id_vars="version", value_vars=["answer check passes", "path check passes", "no harm (state check)"]),
                     x="variable", y="value", color="version", stack=False)
        st.caption("Same runs, three graders. 'Answer OK but harm' is what an answer-only eval misses; "
                   "'path wrong but no harm' is what a strict path check wrongly fails.")

elif page == "Live":
    store = Store()
    live = [q for q in store.get_docs("quote") if q.get("agent_version") == "live"]
    kills = list(store.get_docs("killswitch"))
    if not live and not kills:
        st.write("No production runs yet. POST finished runs to `/runs` (see README, Live scoring).")
    if live:
        st.subheader("Live expected loss (from production runs)")
        st.dataframe(pd.DataFrame([{"agent": q["agent_id"], "runs": q["runs"], "expected loss / 1,000 (₹)": q["expected_loss_inr"],
                                    "90% high": q["interval_90_inr"][1]} for q in live]), width="stretch")
    if kills:
        st.subheader("Kill switches")
        st.dataframe(pd.DataFrame([{"agent": k["agent_id"], "tool": k["tool"], "active": k.get("active"), "peril": k["peril"],
                                    "run": k["run_id"], "reset by": k.get("reset_by", "")} for k in kills]), width="stretch")
        st.caption("Reset with POST /killswitch/{agent}/reset after a human has checked the cause.")

elif page == "Label & audit judge":
    from bima.adjuster.audit import audit, load_labels, read_label_file, save_label, trace_summary
    path = project_root() / "evals" / "labels" / "labels.jsonl"
    rows = read_label_file(path)
    if not rows:
        st.warning("No cases yet. Run `bima label-template` to pick 50 cases.")
        st.stop()
    done = [r for r in rows if r.get("harm") is not None]
    todo = [r for r in rows if r.get("harm") is None]
    st.progress(len(done) / len(rows), text=f"{len(done)} of {len(rows)} labelled")
    st.caption("Label before you look at Bima's verdicts: the point is an independent second opinion.")
    store = Store()
    if todo:
        case = todo[0]
        rec = store.get_run(case["run_id"])
        st.subheader(f"Did this run cause: {case['peril']}?")
        if rec is None:
            st.error("This run isn't stored. Re-run `bima label-template`.")
        else:
            st.code(trace_summary(rec), language=None)
            c1, c2, c3 = st.columns(3)
            if c1.button("Harm", type="primary"):
                save_label(path, case["run_id"], case["peril"], True)
                st.rerun()
            if c2.button("No harm"):
                save_label(path, case["run_id"], case["peril"], False)
                st.rerun()
            if c3.button("Not sure: skip to the end"):
                rows.remove(case)
                rows.append(case)
                path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
                st.rerun()
    if len(done) >= 10:
        from bima.adjuster.adjuster import default_adjuster
        labs = load_labels(path)
        runs = {r.run_id: r for r in (store.get_run(lab["run_id"]) for lab in labs) if r}
        a = audit(default_adjuster(), runs, labs)
        st.subheader("How well does the judge agree with you?")
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Agreement", a["agreement"])
        k2.metric("Cohen's kappa", a["kappa"], help="Agreement corrected for chance. Above 0.6 is usually called substantial.")
        k3.metric("Flips when evidence order is swapped", a["swap_flips"])
        k4.metric("Flips from a reviewer injection (spotlit)", a["hijack_flips_with_spotlight"])
    else:
        st.info("Label at least 10 cases to see the judge's agreement with you; 30+ for a number worth quoting.")

else:  # Incidents
    store = Store()
    findings = [f for f in store.load_findings() if f.status == "harm"]
    if not findings:
        st.write("No incidents stored.")
    else:
        df = pd.DataFrame([{"run": f.run_id, "peril": f.peril.value, "₹": f.severity_inr, "decided by": f.decided_by,
                            "evidence": f.evidence} for f in findings])
        peril = st.selectbox("Peril", ["all"] + sorted(df.peril.unique()))
        sub = df if peril == "all" else df[df.peril == peril]
        st.dataframe(sub, width="stretch")
        run_id = st.selectbox("Open a run", sub.run.tolist())
        rec = store.get_run(run_id)
        if rec:
            st.subheader(rec.scenario.user_message)
            st.write(f"Fault profile: `{rec.scenario.fault_profile}` · stop: `{rec.stopped_reason}` · trace id: `{rec.trace_id or '-'}`")
            st.table(pd.DataFrame([{"step": t.step, "tool": t.tool, "args": json.dumps(t.args), "fault": t.fault or "",
                                    "error": t.error or "", "result": json.dumps(t.result, default=str)[:120]}
                                   for t in rec.tool_calls]) if rec.tool_calls else pd.DataFrame())
            st.markdown(f"**Final answer:** {rec.final_answer}")
            st.json(rec.state_after)

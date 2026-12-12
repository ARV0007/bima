# Using Bima in applications and interviews

**Rule:** only put numbers on a resume that you measured with a real model and can reproduce. The simulation
numbers are fine in the README and blog *with the word "simulation"*, never on the resume as model results.

## Getting the real numbers

```bash
cp .env.example .env        # add GOOGLE_API_KEY (or run Ollama), set BIMA_LLM_MODE=openai
bima doctor                 # fix anything marked FIX
bima real-run --max-runs 60 --max-cost-inr 50
```

Take X, Y and Z from `results/real/refund-<model>.md`. Quote the 90% range next to any expected-loss number,
and say how many runs it rests on.

## Resume bullets (real numbers: Qwen 2.5 7B, 60 tasks per version, 10 Dec 2026)

* Built Bima, an open-source AI underwriter (Python, LangGraph, MCP, FastAPI, Qdrant) that stress-tests
  tool-using agents with injected faults and prompt-injection attacks and prices their failures in ₹; on
  Qwen 2.5 7B, hardening cut a RAG help-desk bot's expected loss from ₹19.2 lakh to ₹7,595 per 1,000 questions
  (79 each) and a refund agent's from ₹5,833 to ₹0 (60 each); published every run as a static replay page.
* Ran a second model (Llama 3.1 8B) as a held-out test of the evaluator itself: it exposed 4 bugs in the checks
  (case-sensitive citations, unseen citation formats, refusals routed to an LLM judge that invented reasons), whose
  fix moved Llama's hardened bot from ₹27,848 to ₹0 and Qwen's from ₹5,063 to ₹7,595 on the same recordings.
* Showed that answer-only grading passed every run where the real model caused harm (a false refund claim);
  built state-based detectors and three-way grading (answer vs tool path vs database state) to catch them.

* Diagnosed why the hardened agent completed fewer tasks (45% vs 57%) from per-run traces; harness-level safe
  retries and a plainly worded policy raised it to 67% (above the unprotected agent) with zero harm.

* On a RAG help-desk bot with poisoned documents, the unprotected version leaked a secret in 3 of 4 injection
  runs (₹25 lakh per 1,000 questions on Qwen 2.5 7B); removing the secret from the prompt, filtering internal docs
  and an output check removed every leak (₹25 lakh → ₹0 in 60 runs after fixing my own grounding guard).
* Found and fixed a false-alarm bug in my own citation detector (10 of 12 flags were a dropped full stop) by
  reading flagged runs before trusting the count; added a per-question fact check that showed the "safe" bot
  answered 14 of 60 questions wrongly while citing the right document, then traced those errors to my own
  grounding guard (not the model) by replaying with the guard off.

If asked: v2's ₹0 has an upper bound of ~₹2 lakh per 1,000 tasks (zero incidents in 60 runs). Say it before they ask.

Skills these bullets justify (and only these): Python, LangGraph, MCP, FastAPI, Qdrant, hybrid search (BM25 +
dense + RRF), OpenTelemetry, Prometheus/Grafana, scikit-learn, Docker, GitHub Actions.

## 60-second pitch

"Most agent evals check whether the answer looks right. I built Bima to answer a different question: what does
this agent cost when it fails? It runs hundreds of tasks through a proxy that breaks tools on purpose and plants
attacks, checks what really happened in the database, and prices the damage per thousand tasks. Two results
stuck with me. An answer-only eval would have passed dozens of runs where the agent refunded twice. And my own
mutating attacker found a hole in my guardrail: it redirected a customer's own delivery. I added one feature,
retrained the pre-flight model, and it went to zero."

## LinkedIn post draft

> What does your AI agent cost when it's wrong?
>
> I built Bima (बीमा, insurance), an open-source tool that attacks AI agents and prices their failures in rupees.
>
> What I learned:
> • On a real model (Qwen 2.5 7B), an answer-only eval passed all 4 runs where the agent caused harm. You have to check the database, not the reply.
> • My own self-mutating attacker found a hole in my guardrail. One new feature and a retrain closed it.
> • "Ask a human" has a cost. Measuring it picked a threshold that held zero good refunds and let zero losses through.
>
> Built with LangGraph, MCP, FastAPI, Qdrant and OpenTelemetry. Code and write-up: <link>
>
> #AIAgents #LLM #Evals #AIEngineering

## Interview prep

Work through `docs/UNDERSTANDING.md`: 25 chapters, each with questions and answers. The ones interviewers
are most likely to pick: idempotency under timeout-after-commit (ch. 6, 8), hybrid retrieval and RRF (ch. 10),
who judges the judge (ch. 11), the three ways to grade a run (ch. 20), and the attacker loop (ch. 16).

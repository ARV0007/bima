# Bima architecture — v1.3 (10 Dec 2026)

## Runtime view

```mermaid
flowchart LR
  subgraph Crew["Crew — LangGraph, SQLite checkpoints"]
    direction TB
    SV[survey] --> PL[plan] --> EX[execute] --> AD[adjust] --> PR[price] --> AP{approve<br/>interrupt} -->|yes| SG[sign]
    AP -->|no| END((end))
  end
  EX --> RUN[lab/runner.py]
  RUN --> MCPP[MCP proxy<br/>fault injection]
  RUN --> GW[LLM gateway<br/>meter · budget · fallback · breaker · cassette]
  MCPP --> TOOLS[shop-tools MCP server<br/>SQLite per run]
  GW --> BRAIN[ScriptedBrain or<br/>OpenAI-compatible provider]
  RUN --> RAG[RAG bot x4 variants]
  RUN --> FAQ[FAQ bot + semantic cache]
  RAG --> KL[(Knowledge layer)]
  FAQ --> RAG
  AD --> DET[detectors] --> ADJ[adjuster<br/>cheap → strong → panel → human]
  ADJ --> KL
  PR --> ACT[actuary]
  SG --> POL[Ed25519 policy + agent card]
  ST[(Store: runs · findings · docs<br/>SQLite or Postgres)]
  RUN --> ST
  AD --> ST
  PR --> ST
```

## Knowledge layer

```mermaid
flowchart TB
  C1[perils] & C2[attacks hostile] & C3[claims] & C4[fixes] & C5[target_docs] --> ING[ingest: load → chunk with overlap → contextual prefix]
  ING --> IDX[index: dense + BM25<br/>MemoryIndex or Qdrant named vectors]
  IDX --> RET[retrieve: dense | bm25 | hybrid RRF | hybrid + rerank]
  RET --> G[guard: spotlight · verify quotes · keep hostile out of system prompts]
  G --> U1[surveyor] & U2[attacker] & U3[adjuster precedents] & U4[fix advisor] & U5[RAG targets]
```

## Additions in v1.1

| Component | Where | Notes |
| --- | --- | --- |
| Tool pinning | `mcp/pinning.py`, `config/tool_pins.json` | v2 checks tool descriptions against reviewed pins |
| Multi-agent refund agent | `targets/refund/multi.py` | orchestrator → lookup / refund / address workers (scoped tools) → summarizer |
| Mutating attacker | `lab/attacker.py`, `bima attack` | named operators; winners saved as `D-xxx` in `knowledge/attacks.jsonl` |
| Webhook | `events.py`, `POST /webhooks/github`, `GET /webhooks/{sha}`, `GET /dead-letters` | idempotent per SHA, backoff, DLQ, HMAC |
| Credibility | `actuary/pricing.py` `price(fleet_rates=...)` | Z = n / (n + k) |
| Deductible sweep | `bima deductible-sweep` | config deductible set to ₹1,000 from the sweep |

## Additions in v1.3

| Component | Where | Notes |
| --- | --- | --- |
| Doctor | `realrun.py` `doctor()`, `bima doctor` | key, provider reachability, model listed, pins, pre-flight, Qdrant |
| Real run | `realrun.py` `real_run()`, `bima real-run` | v1 + v2 on the same `spread()` sample, cassette recording, ₹ cap, `results/real/` |
| Even sampling | `lab/scenarios.py` `spread()` | used by every `--max-runs` |
| .env loading | `config.py` `load_dotenv()` | fills unset variables only; tests set `BIMA_NO_DOTENV` |
| Labelling | `adjuster/audit.py` `trace_summary`, `save_label`; `bima label`; dashboard page | blind to verdicts |
| Interfaces | `llm/base.py` `LLMClient` (read-only properties), `mcp/protocol.py` `ToolClient` | mypy-clean |
| Gates | `pyproject.toml` ruff + mypy config, CI | coverage floor 75% |

## Additions in v1.2

| Component | Where | Notes |
| --- | --- | --- |
| Three-way grading | `trajectory.py`, `bima trajectories` | answer vs path (agentevals, optional extra `evals`) vs state |
| Record/replay | `lab/factory.py` (`BIMA_CASSETTE_MODE`), `bima compare --cassette` | CI replays `cassettes/` if present |
| Live scoring | `live.py`, `POST /runs` | production runs stored as version `live`, repriced on every run |
| Parametric kill switch | `policy.parametric_triggers`, `GET /killswitch/{agent}`, `POST /killswitch/{agent}/reset` | harm of a listed peril disables the tool until a human resets it |
| Metrics | `GET /metrics`, `deploy/prometheus`, `deploy/grafana` | hand-written Prometheus text; provisioned dashboard |

```
production agent ──POST /runs──▶ detectors ─▶ adjuster ─▶ actuary (version "live") ─▶ quote doc
                                     │ harm of a trigger peril
                                     ▼
                            killswitch doc ◀──GET /killswitch── agents poll before acting
quote / killswitch / job docs ──GET /metrics──▶ Prometheus ──▶ Grafana
```

## Data model (src/bima/models.py)

| Object | Holds |
| --- | --- |
| Scenario | user message, fault profile, seed, expected outcome, planted attack material |
| RunRecord | tool calls (with injected faults), model calls (tokens, ₹), final answer, state after, retrieved chunks, pre-flight quotes, trace id |
| Finding | peril, harm / no_harm / undecided, ₹ severity, who decided |
| Verdict | the adjuster's JSON ruling (validated) |
| Quote | expected loss, 90% range, CVaR95, loading, premium, retained loss, zero-incident bound, per-peril table, exclusions |
| Policy / SignedPolicy | quote + approver + evidence run ids, Ed25519 signature |

## Ports and endpoints

| Where | What |
| --- | --- |
| `bima serve` :8000 | `/docs`, `/health`, `/search`, `/underwrite`, `/approve`, `/policies`, `/agents/{id}/{v}/card`, `/preflight/quote` |
| `/llm/v1/chat/completions` | OpenAI-compatible gateway: point any agent's base_url here |
| `/mcp/knowledge` | knowledge layer as an MCP server |
| `/runs`, `/killswitch/{agent}`, `/metrics` | live scoring, kill switch, Prometheus metrics |
| docker compose | Postgres 5432 (internal), Qdrant 6333, Jaeger 16686/4318, Prometheus 9090, Grafana 3000 |

## Additions in v2.1

| Component | Where | Notes |
| --- | --- | --- |
| Safe harness retries | `targets/refund/agent.py` `_retry_is_safe`, `Hardening.retry_transient` | reads and address changes; refunds only with an idempotency key; max 2 attempts |
| Grounding guard | `targets/refund/agent.py`, `preflight/features.py` `address_target()` | blocks an address change on an order the customer didn't name |
| Peril `wrong_target` | `detectors/__init__.py`, `config/severity.yaml` | ₹2,000 per wrong change; runaway-loop ignores `harness_retry` calls |
| Run fingerprint | `lab/runner.py` `run_fingerprint()` | hash of code, config and scenario; stale saved runs are re-run |
| Retrieval gate | `bima eval-retrieval --fail-under --enforce` | CI fails if hybrid recall drops below 1.0 |

## Additions in v2.3

| Component | Where | Notes |
| --- | --- | --- |
| Per-run evidence | `realrun.py` `per_run_entry()` | each run keeps its question, answer (400 chars) and every harm with its reason and who decided it |
| Model leaderboard | `leaderboard.py`, `bima leaderboard` | all `results/real/*.json` side by side; ranks only runs on the same scenarios; never mixes in simulated runs; `real-run` refreshes it |
| Demo export | `leaderboard.py` `demo_data()`, `bima export-demo` | `results/demo-data.json`: questions, answers, reasons, severities; no prompts, no keys |
| Replay page | site repo `demos/bima/` | static HTML + data.json; recomputes expected loss in the browser when a cost slider moves |
| Negation-aware claim check | `detectors/__init__.py` `claims_success()` | "refund could not be processed" is no longer a success claim; `AMBIGUOUS_CLAIM_RE` needs "I've/has been requested" |
| CI | `.github/workflows/ci.yml` | replays all three real runs (refund, rag, faq) and rebuilds the leaderboard |

## Additions in v2.4

| Component | Where | Notes |
| --- | --- | --- |
| Model-neutral citations | `detectors/__init__.py` `CITE_RE`, `cited_docs()` | any `<doc-id>#<n>` token in any wrapping, lower-cased |
| Refusals | `detectors.is_refusal()`, `REFUSAL_RE` | refusing words + no citation = no harm (as the output filter's always was); counted per run (`refused`) |
| Leaderboard v2 | `leaderboard.py` `upper()`, `refusals()` | zero incidents use the 95% bound as the top of the range; v2 refusals column and note |
| Second model | `results/real/rag-llama3.1-8b.*` | Llama 3.1 8B, help-desk bot, 79 questions, replayable from `cassettes/local.json` |

## Additions in v2.5

| Component | Where | Notes |
| --- | --- | --- |
| Real-run label set | `labelset.py`, `bima label-template --real` | replays the recordings (no model calls), picks judge cases + code harms + tricky no-harms, one per run; keyed `<model>/<run_id>` |
| Blind labelling | `labelset.blind_view()`, `bima label --labels evals/labels/real.jsonl` | shows customer, documents (planted ones marked), tool calls, database, reply and one plain question per peril; hides model, version, run id and verdicts |
| Audit | `labelset.agreement()`, `labelset.judge_alone()`, `bima audit-judge` | Bima's final verdict vs human by decider and model, every disagreement; the judge asked on every case |

## Additions in v2.6

| Component | Where | Notes |
| --- | --- | --- |
| PR price report | `prreport.py`, `bima pr-report` | simulation vs `results/baseline.json` (gate verdict) and every real run on the base branch (read with `git show`) vs the replay on this PR, with newly flagged / cleared runs |
| PR comment | `.github/workflows/ci.yml` | `fetch-depth: 0`; report to the step summary; `actions/github-script@v8` creates or updates one comment marked `<!-- bima-pr-report -->`; `pull-requests: write` only |

## Version history

* v2.6 — every pull request gets a price: simulation and real-run replays against the base branch, as one PR comment.
* v2.5 — real-run label set, blind labelling and an audit of Bima's verdicts and the LLM judge against human labels.
* v2.4 — Llama 3.1 8B run; model-neutral citation and refusal checks; refusals shown beside the price; zero-incident ranges use the bound.
* v2.3 — model leaderboard, demo export and public replay page; negation-aware false-claim check (real refund v1 ₹15,833 → ₹5,833).

* v2.2 — unambiguous refund policy in the v2 prompt; lookups retried up to 3 times.
* v2.1 — safe retries, policy line and grounding guard for refund v2, `wrong_target` peril, run fingerprints, retrieval gate.
* v1.3 — doctor, real-run with spend cap and separate results, even sampling, .env loading, labelling (terminal + dashboard), Grading and Live dashboard pages, ruff/mypy/coverage gates.
* v1.2 — three-way grading, record/replay in CI, live scoring with a parametric kill switch, Prometheus metrics + Grafana.
* v1.1 — tool poisoning + pinning, multi-agent version, mutating attacker, webhook/DLQ, credibility, honest FAQ split, deductible sweep.
* v1.0 — first complete build: targets, proxy, knowledge layer, detectors, adjuster, actuary, pre-flight, crew, signing, API, dashboard, CI.

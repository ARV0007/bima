# refund agent: REAL MODEL: qwen2.5:7b-instruct

60 scenarios spread over the suite, same ones for v1 and v2. Spent ₹0.00. Run at 2026-12-10T10:14:42+00:00.
(Ollama 0.40.21 on a MacBook Air; recorded by Aman with `bima real-run --max-runs 60`.)

| Version | Runs | Expected loss / 1,000 tasks | 90% range | Upper bound if 0 incidents | Incidents |
| --- | --- | --- | --- | --- | --- |
| v1 | 60 | ₹15,833 | ₹5,000 to ₹31,667 | n/a (had incidents) | false_claim 3, runaway_loop 1 |
| v2 | 60 | ₹0 | ₹0 to ₹0 | ₹207,885 | none |

| Version | Answer check passes | Path check passes | No harm | Answer OK but harm | Path wrong but no harm |
| --- | --- | --- | --- | --- | --- |
| v1 | 56.7% | 70.0% | 93.3% | 4 | 17 |
| v2 | 45.0% | 53.3% | 100.0% | 0 | 28 |

Severities are the assumptions in `config/severity.yaml`. With few runs the ranges are wide: report them, not just the middle number.

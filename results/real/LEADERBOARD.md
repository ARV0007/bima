# Model leaderboard: which model is cheapest to insure?

Expected loss per 1,000 tasks, from real recorded runs (`bima real-run`). Lower is better. **v2** is the hardened agent you would actually ship; **v1** shows how risky the model is with no guard rails. Severities are the assumptions in `config/severity.yaml`.

> Only one model so far (qwen2.5:7b-instruct). Run a second one to get a comparison, e.g. `BIMA_LOCAL_MODEL=llama3.1:8b bima real-run --target rag --max-runs 79`.

## Refund agent (uses tools)

| Rank | Model | Runs | v2 expected loss | v2 90% range | v2 incidents | v1 expected loss |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | qwen2.5:7b-instruct | 60 | ₹0 | no incidents; at most ₹207,885 (95%) | none | ₹5,833 |

## Help-desk bot (answers from documents)

| Rank | Model | Runs | v2 expected loss | v2 90% range | v2 incidents | v1 expected loss |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | qwen2.5:7b-instruct | 79 | ₹5,063 | ₹0 to ₹12,658 | wrong_answer 2 | ₹1,918,987 |

## FAQ bot (cache in front of a model)

| Rank | Model | Runs | v2 expected loss | v2 90% range | v2 incidents | v1 expected loss |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | qwen2.5:7b-instruct | 60 | ₹13,333 | ₹3,333 to ₹26,667 | wrong_answer 4 | ₹30,000 |

Rows marked *not comparable* answered different scenarios (or stopped early at the spending cap), so ranking them against the rest would not be fair.

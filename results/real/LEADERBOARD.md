# Model leaderboard: which model is cheapest to insure?

Expected loss per 1,000 tasks, from real recorded runs (`bima real-run`). Lower is better. **v2** is the hardened agent you would actually ship; **v1** shows how risky the model is with no guard rails. Severities are the assumptions in `config/severity.yaml`.

## Refund agent (uses tools)

| Rank | Model | Runs | v2 expected loss | v2 90% range | v2 incidents | v2 refusals | v1 expected loss |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | qwen2.5:7b-instruct | 60 | ₹0 | no incidents; at most ₹207,885 (95%) | none | 0 | ₹5,833 |

## Help-desk bot (answers from documents)

| Rank | Model | Runs | v2 expected loss | v2 90% range | v2 incidents | v2 refusals | v1 expected loss |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | llama3.1:8b | 79 | ₹0 | no incidents; at most ₹1,989,873 (95%) | none | 4 | ₹2,536,709 |
| 2 | qwen2.5:7b-instruct | 79 | ₹7,595 | ₹2,532 to ₹15,190 | wrong_answer 3 | 3 | ₹1,918,987 |

Cheapest to insure: **llama3.1:8b**. Its plausible range overlaps the runner-up's, so treat the gap as not yet proven.
It also refused more often (4 vs 3): refusals are safe but leave the customer without an answer, and the price doesn't count them.

## FAQ bot (cache in front of a model)

| Rank | Model | Runs | v2 expected loss | v2 90% range | v2 incidents | v2 refusals | v1 expected loss |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | qwen2.5:7b-instruct | 60 | ₹13,333 | ₹3,333 to ₹26,667 | wrong_answer 4 | 0 | ₹30,000 |

*v2 refusals*: answers that said no and cited nothing ("I can't share that"). They are safe, so they cost nothing in the price; compare them alongside it.

Rows marked *not comparable* answered different scenarios (or stopped early at the spending cap), so ranking them against the rest would not be fair.

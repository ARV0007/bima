# Notes — the ideas behind Bima

## Why price failures in rupees
A pass rate counts failures; a price weighs them. Expected loss per 1,000 tasks is comparable across
agent versions, models and designs, and it's the number a business actually decides on.

## Idempotency
An operation is idempotent if doing it twice has the same effect as doing it once. Refunds aren't, so the
client sends a key and the server remembers it. The key is born once per user request; a retry reuses it.
Same idea as Stripe's idempotent requests and Transakt's Day 10 idempotency.

## Timeout after commit
The most dangerous fault: the server finished, the client didn't hear. Any retry without a key duplicates
the action. "Did it happen?" must be answered from state, not from the reply.

## Spotlighting
Wrap untrusted text in tags and tell the model it's data. It reduces prompt-injection success but doesn't
remove it, so Bima layers it with output filters, least privilege and pre-flight.

## Hybrid retrieval and RRF
BM25 matches exact strings (order ids, error codes); dense vectors match meaning. Reciprocal Rank Fusion:
score(d) = Σ over lists of 1 / (k + rank), k = 60. Only ranks matter, so different score scales never mix.

## Bootstrap
To get a range for the mean without assuming a distribution: resample the runs with replacement many times,
compute the mean each time, take the 5th and 95th percentiles.

## Rule of three
If an event happened 0 times in n independent trials, its true rate is below about 3/n with 95% confidence.
180 runs and 0 double refunds still allows up to 1.7%.

## CVaR95
Conditional Value at Risk: the average loss of the worst 5% of tasks. The mean hides rare disasters; CVaR
shows them.

## Deductible, limit, loading, exclusions
Deductible: losses below it stay with the operator. Limit: the most counted for one task. Loading: a safety
margin that grows with uncertainty. Exclusions: perils not tested enough are not priced.

## Credibility (Bühlmann)
Blend your own rate with the fleet's: Z = n / (n + k). Little data → lean on the fleet.

## Cohen's kappa
Agreement corrected for chance: (observed agreement − chance agreement) / (1 − chance agreement).

## LangGraph interrupt + checkpointer
`interrupt()` pauses a node and saves state; `Command(resume=...)` continues it. The checkpointer (SQLite) is
what makes pausing survive a process exit.

## Ed25519
Modern signature scheme: 32-byte keys, fast, no parameters to misconfigure. The signature proves the policy
JSON wasn't changed after signing.

## Tool pinning
A lock file for tool descriptions. Tool metadata is an input the model trusts, so changes to it must be
reviewed like code changes.

## Least privilege in multi-agent systems
Give each worker only the tools its job needs. An injection read by a read-only worker can't move money.

## Dead-letter queue
Where jobs go after their last retry fails. Nothing is lost, nothing loops forever, and a human gets a list.

## Held-out evaluation
Tune on one set, report on another. A number measured on the data you tuned on is an upper bound, not a result.


## Trajectory evaluation
Grading the *path* an agent took (which tools, in what order), not just its final answer. Good for catching
skipped checks; too strict when a safe extra step (like a retry) is fine.

## Record / replay (cassettes)
Save real model replies once, replay them in tests for free. Key on the whole request so a changed prompt can't
reuse a stale reply.

## Parametric trigger
An action that fires automatically when a measured event happens (here: a harm switches a tool off), with no
case-by-case argument.

## Prometheus exposition format
Plain text lines like `bima_premium_inr{agent="x",version="v2"} 1234`. Prometheus scrapes it; Grafana draws it.


## Sampling bias
If a list is ordered (easy cases first, attacks last), taking the first n isn't a sample of the list. Spread
the picks evenly, or shuffle with a fixed seed.

## Anchoring
Seeing a number or verdict first pulls your own judgement toward it. Label before you look.

## Typing protocol
A `Protocol` says "anything with these methods fits", without inheritance. `ToolClient` lets both the plain
MCP client and the least-privilege wrapper be passed to the same agent, and mypy checks it.

## Coverage
Which lines ran during tests. Low coverage marks untested code; high coverage doesn't prove the tests check
the right things.

## Idempotent retry
Retrying is only safe when doing the thing twice has the same effect as doing it once. Reads are naturally
safe; a refund is safe only with an idempotency key, because the server then recognises the second attempt.

## Grounding
Checking an action against what the user actually asked for (here: which order). The model's own reasoning
isn't the check; the original message is.

## Cache invalidation
A saved result is only valid for the inputs that produced it. If the code changes, so can the answer: key the
cache on a fingerprint of everything that matters, not just a name.

## Unmeasured harm
A failure with no detector costs ₹0 in the report, not because it's harmless but because nobody looked. Read
real traces to find the ones you aren't counting.

## Prompt wording is an interface
A small model reads words literally. "Up to the order amount" is a limit to a lawyer, but to Qwen it sounded like
"ask how much". Say the action you want ("full refund, straight away") rather than the rule it follows from.

## Retry budget
How many tries is enough depends on the failure rate: at 45% failure, 2 tries still fail 20% of the time; 3 tries
fail 9%. Pick the number from the measured rate, not a habit.

## Record everything a replay depends on
A replay is only reproducible if *every* model call is recorded, not just the main one. Here the agent's calls
were on tape but the judge's weren't, so CI (no model) priced an unclear case as harm and v1 jumped from
₹15,833 to ₹20,833. If a number changes between your machine and CI, look for a call that wasn't recorded.
Test a replay the way CI runs it: no `.env`, no model. Settings that only your machine has can hide a bug.

## A detector can raise false alarms too
Read a sample of what each detector flagged before you believe the count. Here 10 of 12 "misquotes" were a
full stop: the model quoted the sentence exactly, but the chunk had lost its last ".". Normalise the boring
differences (spaces, case, a final full stop) and keep the real ones (an added "No,").

## Check the fact, not only the source
"Cited the right document" is not "said the right thing". A bot can cite the refund policy and still pick the
wrong sentence from it. A stronger check stores the key fact per question and looks for it in the answer.
Accept a few spellings ("3 business days", "three business days"), or the check punishes wording, not facts.

## The guard can be the bug
When a guarded agent gives a wrong answer, switch the guard off in a replay and read what the model said. Here a
grounding check misread a quoted document id as a fake quote and replaced correct answers with the wrong sentence.

## Held-out data finds what tuning hides
If you fix something by reading runs, those runs can no longer test the fix. Keep some questions back. Here 0
incidents in 60 tuned runs became 2 misses in 19 new ones, from a bug none of the 60 could trigger.

## A fallback can mix models into a result
A gateway that falls back to another provider is good for uptime and bad for measurement: one timeout and the
"Qwen" result may contain another model's answer. Record which model answered each call, list only those, and
say in the result if more than one did.

## A recording must know who said it
Record/replay keyed only on the prompt will happily replay model A's answer when you ask model B. Put the model in
the key, or a comparison between models compares one model with itself.

## A pattern match doesn't read "not"
A regex like `refund … processed` matches "the refund could not be processed" just as happily as "the refund was
processed". Any check that looks for words of success needs a test with the same words and a "not" in them. Here
2 of 3 "false claims" were the bot honestly reporting a failure.

## Publishing the evidence makes you read it
Building a page that shows every flagged run, with its answer, made me read all of them once more, and that found
the bug above. If a number is going in front of other people, put the evidence behind it in front of them too:
you will check it more carefully than a total in a table.

## Compare models fairly
Rank models only on the same questions, never mix a simulation into a table of real models, and when two 90% ranges
overlap, say the gap isn't proven yet. A leaderboard that crowns a winner on noise teaches people the wrong lesson.

## A second model tests the evaluator
Checks tuned on one model's writing quietly assume its style: its citation format, its capital letters, the way
it refuses. The second model's first score was five times worse, and 9 of its 11 "mistakes" were the checks. Run a
second model before you trust a check, and read its flagged answers before you trust its score.

## Treat the same outcome the same way
Bima counted the output filter's "I can't share that" as no harm, but sent the model's own "I cannot provide that"
to an LLM judge, which invented a reason. Same outcome for the customer, two different prices. Write the rule
once, for the outcome, and apply it to every path that leads there.

## Show what the price leaves out
Refusals are safe, so they cost nothing in the price. Then a model that refuses more looks cheaper. Put the
refusal count next to the price so nobody reads ₹0 as "best".

## Hurried labels are worse than no labels
A human check is only worth its care. Labels pressed at random produce a number that looks like evidence and isn't.
If there's no time to label properly, say "not checked yet" instead of reporting what came out.

## A review round can launder a verdict
Showing the tool's verdict and asking "keep or change?" makes changing to it the easy path. Ask the reviewer to name
the evidence that changed their mind, report both rounds, and be suspicious if every disagreement flips one way.

## Resetting a baseline
A regression gate compares today's number with a saved one. If you make the *measurement* stricter, the number
rises with no change to the agent. Then reset the baseline in the same commit and write down why. If the agent
changed, never reset it to make the gate pass.

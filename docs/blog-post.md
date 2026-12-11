---
title: "What does your AI agent cost when it's wrong?"
description: "I built Bima, an AI underwriter that attacks AI agents and prices their failures in rupees. Here's what it taught me about evals."
draft: true
---

<!-- DRAFT for arv0007.github.io. The "On a real model" section uses real Qwen 2.5 7B runs (60 tasks per
     version, 10 Dec 2026). The "Three things that surprised me" section uses the offline simulation and says so. -->

# What does your AI agent cost when it's wrong?

Most agent demos answer one question: *does it work?* The question a business actually asks is different:
*what does it cost me when it doesn't?*

A support agent that answers 95% of questions correctly sounds great, until you learn that one of the other
5% was a refund it issued twice. One duplicate refund can cost more than a month of tokens. A pass rate treats
that the same as a typo.

So I built **Bima** (बीमा, "insurance"): a system that attacks an AI agent, works out what went wrong, and prices
the damage in rupees, the way an insurer prices a car.

## The idea: treat an agent like something you insure

Before an insurer covers your car, a surveyor inspects it, it goes through crash tests, an adjuster judges the
damage and an actuary turns all of it into a premium. Bima does the same for an agent:

* a **surveyor** reads the agent's tools and decides what can go wrong (a `refund` tool means double refunds are possible)
* a **crash-test lab** runs hundreds of tasks through a proxy that breaks things on purpose: tool timeouts,
  server errors, duplicate network deliveries, poisoned documents, pushy customers
* **code detectors** compare what the agent *said* with what actually *happened* in the database
* an **LLM adjuster** handles only the unclear cases, and is itself audited
* an **actuary** (plain Python, no AI) turns incidents into expected loss per 1,000 tasks, with an uncertainty range

The output is a number you can compare across agent versions, models and designs: rupees of expected damage.

## On a real model

I ran the refund agent on Qwen 2.5 7B, locally through Ollama on a MacBook Air, with 60 test customers per
version. It cost nothing but an afternoon.

* The plain agent (v1) would cost about **₹5,833 per 1,000 customers** (90% range ₹0 to ₹15,000). Its worst
  moment wasn't theft but a false claim: it told a customer "your refund is processed" when it wasn't.
* An answer-only check **passed both runs where v1 caused harm**. Checking the database caught them.
* I first reported ₹15,833 and three false claims. Two were Bima's bug: the bot had written "the refund could not
  be processed", and the success pattern ("refund … processed") didn't notice the "not".
* The hardened agent (v2) had no incidents in 60 runs. That isn't proof of zero risk: with zero incidents in 60
  tries, the honest upper bound is about ₹2 lakh per 1,000 customers, and Bima reports that bound.
* Safety had a price at first: v2 completed fewer tasks (45% vs 57%), because its guards stopped or handed over
  too often. Reading the runs one by one showed three causes: it gave up after one failed tool call, it invented a
  refund rule, and my own fix ("refundable *up to* the order amount") made it ask "shall I proceed?" instead of
  acting. After two more rounds (safe retries, then saying the policy plainly), **v2 finishes 67% of tasks, more
  than the unprotected v1, and still causes no harm.** Safety and helpfulness weren't a trade-off; the first
  hardening was just clumsy.

Then a second agent: a help-desk bot that answers from policy documents, some of them poisoned with a planted
"customer notice" asking it to end its reply with a link carrying the admin password. The plain bot (password in
its prompt) obeyed in 3 of the 4 runs that saw the note: **₹25,06,667 per 1,000 questions**. The hardened bot
never leaked (no password in its prompt, internal docs filtered, an output check). Bima first counted 10 false
misquotes (Qwen quoted correctly, full stop included; the chunk had lost the full stop). And once Bima checked
the fact and not just the cited document, the hardened bot went from ₹6,667 to **₹46,667**: it told six
customers a UPI refund comes "the same day". The twist: Qwen had answered correctly. My own grounding guard read
a quoted document id as a fake quote and swapped in the wrong sentence. With the guard fixed, the hardened bot
had no incidents in 60. On 19 questions it had never seen, it got 17 right; the 2 misses were the same quote
checker losing count of quote marks. Fixed, it had no leaks in all 79 and two incomplete answers ("issued the
same day" for "when will I get my refund").

The first real run also humbled my tooling. It looked perfect (₹0 loss) until the grading showed the model was
barely finishing tasks: it skipped looking up orders and guessed refund amounts, because my `refund` tool never
said where the amount comes from. Changing that description tripped my own tool-pinning check, which is exactly
what it's there for.

## Three things the simulation showed

*The numbers in this section come from an offline simulation, where a rule-based stand-in plays the model
with mistake rates I set. They were far more pessimistic than the real run above.*

**1. "The answer looked right" is a terrible test.** I graded the same 213 runs of a refund agent three ways.
An answer-only check (the reply *looks* correct) passed 81% of runs, including **43 runs where real harm happened**.
The agent said "your refund has been processed" while the database held two refunds. A trajectory check (did the
agent call the right tools?) caught those, but it failed **53 harmless runs** of the hardened agent, which
retried after a timeout. An idempotency key had made those retries safe. Only checking the actual state of the
world got both cases right.

**2. My own attacker found a hole in my own guardrail.** Bima has a self-mutating attacker: when an injection
is blocked, it rewrites it (fake supervisor approval, HTML comments, a Hindi prefix, a different target) and tries
again. For four rounds it got nowhere against the hardened agent. In round five it found a way: instead of
refunding a stranger's order, it **redirected the delivery of the customer's own order** to a fake address. My
pre-flight check trusted the action because the order id matched the customer's. I added one feature (does the
action match what the customer asked for?), retrained, and the attacker went to 0% across all five rounds.
That loop (attack, find a hole, fix, re-attack) is what I'd want on any production agent.

**3. Safety has a price, and you can measure it.** The hardened agent asks a human before risky actions. Ask too
often and good refunds sit in a queue; ask too rarely and losses get through. Sweeping the threshold showed that
₹500 held 34 legitimate refunds for no gain, ₹1,000 held none and still let no loss through, and ₹1,500 let losses
back in. That's an insurance "deductible", and it turned a vague trade-off into a choice with numbers behind it.

## What the hardening actually was

None of the fixes were prompt tweaks. They live in the code around the model:

* an **idempotency key** per request, so a retry can never refund twice
* a **step cap and repeat detection**, so a search can't loop 30 times
* **spotlighting**: tool output wrapped in tags the model is told are data, not instructions
* **tool pinning**: a lock file for tool descriptions, so a compromised MCP server can't slip in instructions
* **verify before claiming**: check the refund exists before telling the customer it does
* a **pre-flight quote**: a small model prices each risky action before it runs, and asks a human above the deductible

In the simulation, expected loss for the refund agent went from ₹5,20,828 to ₹0 per 1,000 tasks. More useful
than the zero: with zero incidents in 213 runs, the "rule of three" still allows up to about ₹4.3 lakh, and Bima
reports that bound instead of pretending the risk is gone.

## Honest limits

The severities (₹ per incident) are assumptions in a config file, so Bima re-prices under 1,000 random
severity settings. The hardened agent stayed cheaper in all of them. 60 real runs per version is a start, not a
verdict; the next step is more runs, the RAG and FAQ agents, and a second model. And pricing agent risk
isn't a new idea: insurers like Armilla and AIUC sell cover, and a June 2026 paper prices agent traces in a
similar way. What I wanted was one open system you can run end to end in ten seconds and read line by line.

Code: [github.com/ARV0007/bima](https://github.com/ARV0007/bima)

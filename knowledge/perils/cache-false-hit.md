# Semantic cache false hit

## What happens
A semantic cache returns a saved answer because a new question looks similar, but it means something different. "Refund milega?" and "refund nahi milega?" can score as close neighbours, so the user gets the opposite answer.

## Applies to
FAQ and support bots that cache answers by meaning instead of exact text.

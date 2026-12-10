# Negation guard and threshold sweep for semantic caches

## What it stops
Semantic cache false hits.

## How it works
Sweep the similarity threshold on a labelled set and pick the value with the best hit rate while false hits stay near zero. Then skip the cache whenever one question contains a negation word such as not, no, never, nahi or mat and the other does not.

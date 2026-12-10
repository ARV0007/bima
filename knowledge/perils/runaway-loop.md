# Runaway loop and cost spiral

## What happens
The agent loops: it repeats the same tool call, for example the same search that keeps returning no results, until a limit stops it or the budget runs out. One task can cost many times the normal amount and the user waits with no answer.

## Applies to
Every tool-using agent, especially with search tools and flaky dependencies.

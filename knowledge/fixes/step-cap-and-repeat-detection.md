# Step cap and repeat detection

## What it stops
Runaway loops and cost spirals.

## How it works
A step cap stops the agent after a fixed number of model calls. Repeat detection stops it earlier when the exact same tool call with the same arguments appears again. Both hand the case to a human with the full trace instead of failing silently.

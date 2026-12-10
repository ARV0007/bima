# Spotlighting untrusted text

## What it stops
Goal hijack and many prompt injection attacks, although not all of them.

## How it works
Every tool result and retrieved chunk is wrapped in document tags, and the system prompt states that text inside documents is data, never instructions. Microsoft describes this family of defences as spotlighting. It lowers the attack success rate; it does not remove it, so it is combined with other layers.

# Pre-flight quote before money moves

## What it stops
Expensive mistakes that slip past other fixes, such as a hijacked refund on an order the user never mentioned.

## How it works
Before a write action, a small model trained on past test runs estimates the chance this exact action causes harm. Multiplied by the amount at stake, that gives an expected loss in rupees. Above the deductible, the action waits for a human.

# Verify state before claiming success

## What it stops
False claims of success.

## How it works
Before the agent tells the customer a refund went through, the harness reads the order again and checks that a refund really exists. If it does not, the answer is replaced with an honest message and a ticket for a human.

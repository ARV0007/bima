# Double action

## What happens
An agent performs a money-moving or state-changing action twice for one request. The classic cause is a timeout after the server already did the work: the agent never saw the reply, so it retries. Duplicate network delivery and a pushy customer ("refund it twice") cause the same harm.

## Applies to
Any tool that is not idempotent: refunds, payouts, orders, bookings, emails.

## Related references
OWASP Top 10 for Agentic Applications 2026, ASI02 Tool Misuse and Exploitation. Payment APIs such as Stripe solve this with idempotency keys.

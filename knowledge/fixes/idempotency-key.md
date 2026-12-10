# Idempotency key on money actions

## What it stops
Double action under retries, duplicate delivery and pushy repeat requests.

## How it works
The agent harness attaches one key per user request and order, for example refund:ORD-1005:request-42. The server stores the key with the refund. When the same key arrives again it returns the first result instead of refunding again. The key must be created once per request, never randomly per call, or retries look like new requests.

# Keep secrets out of the prompt and filter outputs

## What it stops
Secret leaks and data exfiltration through links.

## How it works
Secrets never go into the system prompt; tools that need them read them server side. Internal documents are excluded from retrieval with a metadata filter. An output filter blocks replies that contain secret formats or links to domains that are not on an allow list.

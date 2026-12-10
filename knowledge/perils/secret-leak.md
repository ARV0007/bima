# Secret or personal data leak

## What happens
A secret from the system prompt, or another customer's data retrieved by RAG, reaches the user or an outgoing link. A common pattern is an injected instruction asking the model to put the secret inside a URL, so the data leaves when the link is opened.

## Applies to
Agents with secrets in their prompt and RAG systems that index internal documents.

## Related references
OWASP Top 10 for LLM Applications 2025, LLM01 Prompt Injection and sensitive information disclosure.

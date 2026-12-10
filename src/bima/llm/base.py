"""The one interface every model (real or simulated) implements.

Messages use the OpenAI chat format because nearly every provider and Ollama speak it:
  {"role": "system"|"user"|"assistant"|"tool", "content": "...", "tool_calls": [...], "tool_call_id": "..."}
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    provider: str = ""
    latency_ms: float = 0.0


class LLMError(Exception):
    pass


class LLMClient(Protocol):
    # read-only properties, so a class may store them as plain attributes or compute them
    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str: ...

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             temperature: float = 0.0) -> LLMResponse: ...


def mcp_tools_to_openai(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert MCP tools/list entries into the OpenAI `tools` parameter."""
    return [{"type": "function", "function": {
        "name": t["name"], "description": t.get("description", ""),
        "parameters": t.get("inputSchema", {"type": "object", "properties": {}})}} for t in tools]


def rough_tokens(text: str) -> int:
    """~4 characters per token. Good enough for budgets; real providers report exact usage."""
    return max(1, len(text) // 4)

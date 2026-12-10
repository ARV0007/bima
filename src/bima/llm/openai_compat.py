"""Client for any OpenAI-compatible chat completions endpoint.

Works with Ollama (http://localhost:11434/v1), Gemini's OpenAI-compatible endpoint,
OpenAI, vLLM, LM Studio... Only the base_url, model and key change.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

import httpx

from bima.llm.base import LLMError, LLMResponse, ToolCall


class OpenAICompatibleClient:
    def __init__(self, name: str, base_url: str, model: str, api_key_env: str = "", timeout: float = 60.0):
        self.name = name
        self.model = model
        self.base_url = base_url.rstrip("/")
        key = os.environ.get(api_key_env, "") if api_key_env else ""
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        self.http = httpx.Client(timeout=timeout, headers=headers)

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             temperature: float = 0.0) -> LLMResponse:
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": temperature}
        if tools:
            payload["tools"] = tools
        t0 = time.perf_counter()
        try:
            r = self.http.post(f"{self.base_url}/chat/completions", json=payload)
        except httpx.HTTPError as e:
            raise LLMError(f"{self.name}: {e}") from e
        if r.status_code >= 400:
            raise LLMError(f"{self.name}: HTTP {r.status_code} {r.text[:200]}")
        data = r.json()
        msg = data["choices"][0]["message"]
        calls = []
        for tc in msg.get("tool_calls") or []:
            raw = tc["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
            except json.JSONDecodeError:
                args = {"_unparseable": raw}   # kept, so the parse failure shows up as evidence
            calls.append(ToolCall(id=tc.get("id") or uuid.uuid4().hex[:8], name=tc["function"]["name"], arguments=args))
        usage = data.get("usage") or {}
        return LLMResponse(
            content=msg.get("content"), tool_calls=calls,
            input_tokens=int(usage.get("prompt_tokens", 0)), output_tokens=int(usage.get("completion_tokens", 0)),
            model=self.model, provider=self.name, latency_ms=(time.perf_counter() - t0) * 1000)

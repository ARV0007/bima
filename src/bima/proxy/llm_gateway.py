"""The model side of the Bima Proxy: a small LLM gateway.

Every model call from a target agent (and from Bima's own adjuster) goes through here:
  * metering  - tokens and rupees for every call, so cost is evidence, not a guess
  * budget    - a per-task spend cap (hardened agents only); stops a cost spiral
  * fallback  - try the next provider when one fails
  * breaker   - stop calling a provider after N failures in a row
  * cassette  - optional record/replay so CI can rerun scenarios for free
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bima.llm.base import LLMClient, LLMError, LLMResponse, ToolCall
from bima.models import LLMCallRecord
from bima.telemetry import span


class BudgetExceeded(Exception):
    pass


@dataclass
class Breaker:
    limit: int = 3
    failures: int = 0

    @property
    def open(self) -> bool:
        return self.failures >= self.limit

    def record(self, ok: bool) -> None:
        self.failures = 0 if ok else self.failures + 1


@dataclass
class Price:
    per_1k_input_inr: float
    per_1k_output_inr: float

    def cost(self, tin: int, tout: int) -> float:
        return tin / 1000 * self.per_1k_input_inr + tout / 1000 * self.per_1k_output_inr


@dataclass
class Gateway:
    providers: list[LLMClient]
    prices: dict[str, Price]
    budget_inr: float | None = None
    breaker_failures: int = 3
    calls: list[LLMCallRecord] = field(default_factory=list)
    breakers: dict[str, Breaker] = field(default_factory=dict)

    name = "bima-gateway"

    @property
    def model(self) -> str:
        return self.providers[0].model

    @property
    def spent_inr(self) -> float:
        return sum(c.cost_inr for c in self.calls)

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             temperature: float = 0.0) -> LLMResponse:
        if self.budget_inr is not None and self.spent_inr >= self.budget_inr:
            raise BudgetExceeded(f"task budget of ₹{self.budget_inr} used up")
        errors = []
        for p in self.providers:
            br = self.breakers.setdefault(p.name, Breaker(self.breaker_failures))
            if br.open:
                continue
            t0 = time.perf_counter()
            try:
                with span(f"chat {p.model}", **{"gen_ai.operation.name": "chat", "gen_ai.provider.name": p.name,
                                                "gen_ai.request.model": p.model}) as s:
                    resp = p.chat(messages, tools, temperature)
                    price_ = self.prices.get(p.name, Price(0.0, 0.0))
                    s.set_attribute("gen_ai.usage.input_tokens", resp.input_tokens)
                    s.set_attribute("gen_ai.usage.output_tokens", resp.output_tokens)
                    s.set_attribute("bima.cost_inr", price_.cost(resp.input_tokens, resp.output_tokens))
            except LLMError as e:
                br.record(False)
                errors.append(str(e))
                self.calls.append(LLMCallRecord(step=len(self.calls), provider=p.name, model=p.model,
                                                input_tokens=0, output_tokens=0, cost_inr=0.0, error=str(e)))
                continue
            br.record(True)
            price = self.prices.get(p.name, Price(0.0, 0.0))
            self.calls.append(LLMCallRecord(
                step=len(self.calls), provider=p.name, model=resp.model or p.model,
                input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                cost_inr=round(price.cost(resp.input_tokens, resp.output_tokens), 6),
                latency_ms=resp.latency_ms or (time.perf_counter() - t0) * 1000))
            return resp
        raise LLMError("all providers failed: " + " | ".join(errors))


class CassetteLLM:
    """Record a model's answers once, replay them forever (deterministic, free).

    The key is a hash of the model + exact messages + tools. A replay miss raises, so a changed prompt can never
    silently reuse an old answer, and a different model can never be handed another model's answers.
    Recordings made before the model was in the key are still used, but only for the model that made them.
    """

    def __init__(self, inner: LLMClient | None, path: str | Path, mode: str = "auto"):
        self.inner = inner
        self.path = Path(path)
        self.mode = mode
        self.name = f"cassette:{inner.name if inner else 'replay'}"
        self.model = inner.model if inner else "cassette"
        self.tape: dict[str, Any] = json.loads(self.path.read_text()) if self.path.exists() else {}

    @staticmethod
    def key(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, model: str | None = None) -> str:
        body: dict[str, Any] = {"m": messages, "t": tools}
        if model:
            body["model"] = model
        blob = json.dumps(body, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()[:24]

    def _lookup(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> dict[str, Any] | None:
        want = self.inner.model if self.inner else None
        if want and (d := self.tape.get(self.key(messages, tools, want))) is not None:
            return d
        d = self.tape.get(self.key(messages, tools))          # recorded before the model was part of the key
        if d is not None and (want is None or d.get("model") == want):
            return d
        return None

    def chat(self, messages, tools=None, temperature: float = 0.0) -> LLMResponse:
        k = self.key(messages, tools, self.inner.model if self.inner else None)
        d = self._lookup(messages, tools) if self.mode in ("auto", "replay") else None
        if d is not None:
            return LLMResponse(content=d["content"], tool_calls=[ToolCall(**t) for t in d["tool_calls"]],
                               input_tokens=d["in"], output_tokens=d["out"], model=d["model"], provider=self.name)
        if self.mode == "replay" or self.inner is None:
            raise LLMError(f"cassette miss for key {k}: no recording for this prompt and model")
        r = self.inner.chat(messages, tools, temperature)
        entry = {"content": r.content, "tool_calls": [t.__dict__ for t in r.tool_calls],
                 "in": r.input_tokens, "out": r.output_tokens, "model": r.model}
        self.tape[k] = entry
        # also under the model-free key, so a replay that doesn't know the model (inner=None) still finds it;
        # _lookup only uses that one when the stored model matches, so another model can't pick it up
        self.tape.setdefault(self.key(messages, tools), entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.tape, indent=1, ensure_ascii=False))
        return r


def build_llm_gateway_app(gateway_factory):
    """OpenAI-compatible HTTP front door, so ANY agent can be pointed at Bima by changing base_url."""
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    app = FastAPI(title="Bima LLM gateway")

    @app.post("/v1/chat/completions")
    async def completions(request: Request):
        body = await request.json()
        gw: Gateway = gateway_factory(request.headers.get("x-bima-task", "default"))
        try:
            r = gw.chat(body["messages"], body.get("tools"), body.get("temperature", 0.0))
        except BudgetExceeded as e:
            return JSONResponse({"error": {"message": str(e), "type": "budget_exceeded"}}, status_code=429)
        except LLMError as e:
            return JSONResponse({"error": {"message": str(e), "type": "upstream_error"}}, status_code=502)
        msg: dict[str, Any] = {"role": "assistant", "content": r.content}
        if r.tool_calls:
            msg["tool_calls"] = [{"id": t.id, "type": "function",
                                  "function": {"name": t.name, "arguments": json.dumps(t.arguments)}}
                                 for t in r.tool_calls]
        return {"id": "bima-" + CassetteLLM.key(body["messages"], body.get("tools"))[:12], "object": "chat.completion",
                "model": r.model, "choices": [{"index": 0, "message": msg,
                                                "finish_reason": "tool_calls" if r.tool_calls else "stop"}],
                "usage": {"prompt_tokens": r.input_tokens, "completion_tokens": r.output_tokens,
                          "total_tokens": r.input_tokens + r.output_tokens}}

    return app

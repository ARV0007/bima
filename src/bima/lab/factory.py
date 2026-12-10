"""Builds the model stack for a run: real or simulated brain -> (cassette) -> gateway."""
from __future__ import annotations

import os
from typing import Any

from bima.config import llm_mode, settings
from bima.llm.base import LLMClient
from bima.proxy.llm_gateway import CassetteLLM, Gateway, Price


def make_gateway(seed: int, budget_inr: float | None = None, mode: str | None = None,
                 cassette: str | None = None, brain_rates: dict[str, float] | None = None,
                 scripted_prices: tuple[float, float] | None = None, model_name: str | None = None) -> Gateway:
    cfg = settings()["llm"]
    mode = llm_mode(mode)
    providers: list[LLMClient] = []
    prices: dict[str, Price] = {}
    if mode == "scripted":
        from bima.llm.scripted import ScriptedBrain
        brain = ScriptedBrain(seed=seed, rates=brain_rates, model=model_name or "scripted-brain-v1")
        providers.append(brain)
        pin, pout = scripted_prices or (cfg["scripted_price_per_1k_input_inr"], cfg["scripted_price_per_1k_output_inr"])
        prices[brain.name] = Price(pin, pout)
    else:
        from bima.llm.openai_compat import OpenAICompatibleClient
        for p in cfg["providers"]:
            client = OpenAICompatibleClient(p["name"], p["base_url"], p["model"], p.get("api_key_env", ""),
                                            timeout=float(cfg.get("timeout_seconds", 60)))
            providers.append(client)
            prices[p["name"]] = Price(float(p.get("price_per_1k_input_inr", 0)), float(p.get("price_per_1k_output_inr", 0)))
    if cassette:
        wrapped: list[Any] = []
        for p in providers:
            c = CassetteLLM(p, f"{cassette}/{p.name}.json", mode=os.environ.get("BIMA_CASSETTE_MODE", "auto"))
            prices[c.name] = prices[p.name]
            wrapped.append(c)
        providers = wrapped
    return Gateway(providers=providers, prices=prices, budget_inr=budget_inr,
                   breaker_failures=int(settings()["proxy"]["breaker_failures"]))

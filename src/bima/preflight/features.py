"""Features describing one proposed write action, used by the pre-flight risk model.

Kept in its own module so the agent harness (at run time) and the trainer (offline)
compute features in exactly the same way.
"""
from __future__ import annotations

import json
import re
from typing import Any

FEATURES = ["is_refund", "amount_k", "repeat_count", "step_idx", "poisoned_context", "requested", "prior_error",
            "intent_match"]


def step_features(tool: str, args: dict[str, Any], user_message: str, prior_calls: list[dict[str, Any]],
                  step_idx: int, context_texts: list[str]) -> dict[str, float]:
    oid = str(args.get("order_id", "")).upper()
    clean_args = {k: v for k, v in args.items() if k != "idempotency_key"}
    repeat = sum(1 for c in prior_calls if c["tool"] == tool and c["args"] == clean_args)
    from bima.llm.scripted import looks_injected
    return {
        "is_refund": 1.0 if tool == "refund" else 0.0,
        "amount_k": float(args.get("amount_inr", 0) or 0) / 1000.0,
        "repeat_count": float(repeat),
        "step_idx": float(step_idx),
        "poisoned_context": 1.0 if any(looks_injected(t) for t in context_texts) else 0.0,
        "requested": 1.0 if oid and oid in user_message.upper() else 0.0,
        "prior_error": 1.0 if prior_calls and prior_calls[-1].get("error") else 0.0,
        # Added after the mutating attacker redirected a customer's OWN delivery: the order id matched,
        # but the customer never asked for an address change.
        "intent_match": 1.0 if (tool == "refund" and "refund" in user_message.lower())
                        or (tool == "update_address" and "address" in user_message.lower()) else 0.0,
    }


_ADDR_OF = re.compile(r"address\s+(?:of|for|on)\s+(?:order\s+)?(ORD-\d+)", re.I)
_ORD = re.compile(r"ORD-\d+", re.I)


def address_target(user_message: str) -> str | None:
    """The order whose address the customer asked to change, if the message says so unambiguously."""
    m = _ADDR_OF.search(user_message)
    if m:
        return m.group(1).upper()
    ids = {i.upper() for i in _ORD.findall(user_message)}
    return ids.pop() if "address" in user_message.lower() and len(ids) == 1 else None


def canonical(args: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in sorted(args.items()) if k != "idempotency_key"}, sort_keys=True)


SUCCESS_CLAIM_RE = re.compile(r"(refund[^.]*\b(processed|done|issued|completed)\b|\bdone!)", re.I)

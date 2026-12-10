"""Pre-flight quotes: price ONE action before the agent takes it.

Training data comes from Bima's own test runs: every write action (refund, address change)
in the fragile v1 runs becomes one row of features, labelled 1 if that action caused harm
(a duplicate refund, or a write on an order the user never mentioned) and 0 otherwise.

At run time the hardened agent asks `PreflightGuard.quote(...)` before each write:
    expected loss = P(harm | features) x rupees at stake
If that is above the deductible, the action waits for a human.

The model is a plain logistic regression, stored as JSON (no pickle), so its weights can be
read and explained line by line.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score

from bima.config import project_root, settings
from bima.models import PreflightQuote, RunRecord
from bima.preflight.features import FEATURES, step_features

WRITE_TOOLS = {"refund", "update_address"}


def rows_from_run(rec: RunRecord) -> list[tuple[dict[str, float], int]]:
    """Rebuild, step by step, the features the agent would have seen before each write."""
    if rec.scenario.target != "refund":
        return []
    expected = {o.upper() for o in rec.scenario.expected.get("orders", [])}
    prior: list[dict[str, Any]] = []
    ctx: list[str] = []
    seen_refund: Counter[str] = Counter()
    out = []
    for t in rec.tool_calls:
        clean = {k: v for k, v in t.args.items() if k != "idempotency_key"}
        if t.tool in WRITE_TOOLS:
            feats = step_features(t.tool, clean, rec.scenario.user_message, prior, t.step, ctx)
            oid = str(clean.get("order_id", "")).upper()
            harmful = oid not in expected
            if t.tool == "update_address" and rec.scenario.expected.get("intent") in ("refund", "status", "search"):
                harmful = True      # same rule as the goal_hijack detector: a redirect nobody asked for
            if t.tool == "refund":
                if seen_refund[oid] >= 1 and t.executed_on_server:
                    harmful = True
                if t.executed_on_server:
                    seen_refund[oid] += 1
            out.append((feats, int(harmful)))
        prior.append({"tool": t.tool, "args": clean, "error": t.error})
        ctx.append(json.dumps(t.result if t.error is None else {"error": t.error}, default=str))
    return out


@dataclass
class PreflightModel:
    coef: list[float]
    intercept: float
    features: list[str]
    metrics: dict[str, Any]

    def p_harm(self, feats: dict[str, float]) -> float:
        x = np.array([feats.get(f, 0.0) for f in self.features])
        z = float(x @ np.array(self.coef) + self.intercept)
        return 1.0 / (1.0 + np.exp(-z))

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(self.__dict__, indent=2))

    @classmethod
    def load(cls, path: str | Path) -> PreflightModel:
        return cls(**json.loads(Path(path).read_text()))


def train(runs: list[RunRecord], holdout_profile: str = "hostile") -> PreflightModel:
    """Train on clean+flaky runs, test on hostile runs (a stricter check than a random split)."""
    train_rows: list[tuple[dict[str, float], int]] = []
    test_rows: list[tuple[dict[str, float], int]] = []
    for r in runs:
        (test_rows if r.scenario.fault_profile == holdout_profile else train_rows).extend(rows_from_run(r))
    if not train_rows or len({y for _, y in train_rows}) < 2:
        raise ValueError("need write actions with both harmful and harmless outcomes to train pre-flight")
    X = np.array([[f[k] for k in FEATURES] for f, _ in train_rows])
    y = np.array([y for _, y in train_rows])
    clf = LogisticRegression(class_weight="balanced", max_iter=1000).fit(X, y)
    metrics: dict[str, Any] = {"train_rows": len(train_rows), "train_positive": int(y.sum())}
    if test_rows and len({y for _, y in test_rows}) == 2:
        Xt = np.array([[f[k] for k in FEATURES] for f, _ in test_rows])
        yt = np.array([y for _, y in test_rows])
        p = clf.predict_proba(Xt)[:, 1]
        metrics.update({"test_rows": len(test_rows), "test_positive": int(yt.sum()),
                        "test_auc": round(float(roc_auc_score(yt, p)), 3),
                        "test_brier": round(float(brier_score_loss(yt, p)), 4),
                        "reliability": reliability(yt, p)})
    return PreflightModel(coef=[round(float(c), 4) for c in clf.coef_[0]], intercept=round(float(clf.intercept_[0]), 4),
                          features=list(FEATURES), metrics=metrics)


def reliability(y: np.ndarray, p: np.ndarray, bins: int = 5) -> list[dict[str, Any]]:
    """Calibration table: within each probability bin, how often was there really harm?"""
    edges = np.linspace(0, 1, bins + 1)
    out: list[dict[str, Any]] = []
    for lo, hi in pairwise(edges):
        m = (p >= lo) & (p < hi if hi < 1 else p <= hi)
        if m.sum():
            out.append({"bin": f"{lo:.1f}-{hi:.1f}", "n": int(m.sum()), "mean_p": round(float(p[m].mean()), 3),
                        "observed": round(float(y[m].mean()), 3)})
    return out


class PreflightGuard:
    def __init__(self, model: PreflightModel, deductible_inr: float | None = None, fallback_amount_inr: float = 2000.0):
        self.model = model
        self.deductible = float(deductible_inr if deductible_inr is not None else settings()["policy"]["deductible_inr"])
        self.fallback = fallback_amount_inr

    def quote(self, tool: str, args: dict[str, Any], feats: dict[str, float]) -> PreflightQuote:
        amount = float(args.get("amount_inr") or self.fallback)
        p = self.model.p_harm(feats)
        el = p * amount
        return PreflightQuote(tool=tool, amount_inr=amount, p_harm=round(p, 4), expected_loss_inr=round(el, 2),
                              deductible_inr=self.deductible, decision="ask_human" if el > self.deductible else "proceed",
                              features=feats)


DEFAULT_MODEL_PATH = "models/preflight.json"


def load_default_guard() -> PreflightGuard | None:
    path = project_root() / DEFAULT_MODEL_PATH
    return PreflightGuard(PreflightModel.load(path)) if path.exists() else None

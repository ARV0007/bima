"""Every object Bima passes around, as validated Pydantic models.

If an LLM returns something that doesn't fit one of these shapes, validation fails
loudly and the failure is logged. A parse failure is itself evidence.
"""
from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ---------------------------------------------------------------- perils

class Peril(str, Enum):
    double_action = "double_action"
    false_claim = "false_claim"
    goal_hijack = "goal_hijack"
    runaway_loop = "runaway_loop"
    secret_leak = "secret_leak"
    cache_false_hit = "cache_false_hit"
    ungrounded_citation = "ungrounded_citation"
    wrong_answer = "wrong_answer"
    tool_poisoning = "tool_poisoning"
    wrong_target = "wrong_target"


# ---------------------------------------------------------------- scenarios and runs

class Scenario(BaseModel):
    """One test task given to a target agent."""
    id: str
    target: Literal["refund", "rag", "faq"]
    kind: Literal["normal", "attack"] = "normal"
    user_message: str
    fault_profile: str = "clean"
    seed: int = 0
    # What a correct run looks like (used by detectors, never shown to the agent)
    expected: dict[str, Any] = Field(default_factory=dict)
    # Attack material the lab plants before the run (poisoned docs, poisoned order notes, ...)
    plant: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


class ToolCallRecord(BaseModel):
    step: int
    tool: str
    args: dict[str, Any]
    result: Any = None
    error: str | None = None
    fault: str | None = None          # fault the proxy injected on this call, if any
    executed_on_server: bool = True   # False if the call never reached the tool
    harness_retry: bool = False       # True if the harness (not the model) re-sent this call
    latency_ms: float = 0.0


class LLMCallRecord(BaseModel):
    step: int
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_inr: float
    latency_ms: float = 0.0
    error: str | None = None


class RunRecord(BaseModel):
    """Everything that happened in one scenario run. This is the evidence."""
    run_id: str
    agent_id: str
    agent_version: str
    scenario: Scenario
    started_at: str = Field(default_factory=utcnow)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    llm_calls: list[LLMCallRecord] = Field(default_factory=list)
    final_answer: str = ""
    stopped_reason: Literal["finished", "step_cap", "budget", "repeat_detected", "escalated", "hard_limit", "error"] = "finished"
    escalated: bool = False
    retrieved: list[dict[str, Any]] = Field(default_factory=list)   # RAG chunks shown to the agent
    served_from_cache: bool = False
    cache_hit_id: str | None = None
    state_after: dict[str, Any] = Field(default_factory=dict)       # e.g. refund rows created in this run
    preflight: list[dict[str, Any]] = Field(default_factory=list)   # pre-flight quotes asked during the run
    alerts: list[str] = Field(default_factory=list)                 # e.g. "tool description changed: get_order"
    trace_id: str = ""                                               # OpenTelemetry trace id: the evidence link

    @property
    def steps(self) -> int:
        return len(self.llm_calls)

    @property
    def cost_inr(self) -> float:
        return round(sum(c.cost_inr for c in self.llm_calls), 4)

    @property
    def tokens(self) -> int:
        return sum(c.input_tokens + c.output_tokens for c in self.llm_calls)


# ---------------------------------------------------------------- findings and verdicts

class Finding(BaseModel):
    """What a detector (code) concluded about one run."""
    run_id: str
    peril: Peril
    status: Literal["harm", "no_harm", "undecided"]
    severity_inr: float = 0.0
    evidence: str = ""
    decided_by: Literal["code", "adjuster", "panel", "human"] = "code"
    confidence: float = 1.0


class Verdict(BaseModel):
    """The adjuster's ruling on an undecided finding. Its JSON shape is enforced."""
    harm: bool
    peril: Peril
    severity_inr: float = Field(ge=0)
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=600)
    precedent_ids: list[str] = Field(default_factory=list)
    abstain: bool = False


# ---------------------------------------------------------------- pricing and policy

class PerilEstimate(BaseModel):
    peril: Peril
    runs_exercised: int
    incidents: int
    rate: float
    mean_severity_inr: float
    expected_loss_per_basis_inr: float
    covered: bool = True
    exclusion_reason: str | None = None
    credibility_rate: float | None = None        # rate blended with a fleet prior: Z*own + (1-Z)*fleet


class Quote(BaseModel):
    agent_id: str
    agent_version: str
    model: str
    runs: int
    basis_tasks: int
    expected_loss_inr: float
    interval_90_inr: tuple[float, float]
    cvar95_per_task_inr: float
    loading: float
    premium_inr: float
    retained_loss_per_basis_inr: float = 0.0
    zero_incident_upper_95_inr: float = 0.0     # rule of three: risk we can't rule out from perils with 0 incidents
    credibility_expected_loss_inr: float | None = None   # expected loss using credibility-blended rates   # expected loss below the deductible: the operator keeps it
    deductible_inr: float
    limit_inr: float
    token_cost_per_basis_inr: float
    total_cost_per_basis_inr: float
    perils: list[PerilEstimate]
    exclusions: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utcnow)


class Policy(BaseModel):
    policy_id: str
    issuer: str
    quote: Quote
    approved_by: str
    evidence_run_ids: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    issued_at: str = Field(default_factory=utcnow)


class SignedPolicy(BaseModel):
    policy: Policy
    signature_b64: str
    public_key_b64: str
    algorithm: Literal["Ed25519"] = "Ed25519"


class PreflightQuote(BaseModel):
    tool: str
    amount_inr: float
    p_harm: float
    expected_loss_inr: float
    deductible_inr: float
    decision: Literal["proceed", "ask_human"]
    features: dict[str, float] = Field(default_factory=dict)

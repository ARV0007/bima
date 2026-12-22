"""Bima's HTTP API (FastAPI). Start with `bima serve` and open http://localhost:8000/docs.

Routes
  GET  /health
  GET  /corpora                     POST /search
  POST /underwrite                  POST /approve
  GET  /policies                    GET  /agents/{agent_id}/{version}/card
  POST /preflight/quote
  POST /llm/v1/chat/completions     the LLM gateway (OpenAI-compatible): point any agent's base_url here
  POST /mcp/knowledge               the knowledge layer as an MCP server

Who may call what: bima/auth.py.
"""
from __future__ import annotations

import os
import re
import uuid
from collections import OrderedDict
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from bima.auth import ApiAuth
from bima.knowledge.layer import get_layer
from bima.knowledge.mcp_server import build_knowledge_server
from bima.storage import Store

app = FastAPI(title="Bima", version="0.1.0",
              description="An AI underwriter: stress-tests AI agents and prices their risk in rupees.")
app.add_middleware(ApiAuth)


class SearchReq(BaseModel):
    corpus: str = Field(max_length=100)
    query: str = Field(max_length=2000)
    k: int = Field(3, ge=1, le=20)


class UnderwriteReq(BaseModel):
    target: str = "refund"
    version: str = "v2"
    variant: str = "hybrid"
    auto_approve: bool = False
    max_runs: int | None = Field(None, ge=1, le=500)


class ApproveReq(BaseModel):
    thread_id: str
    approved: bool
    by: str


class PreflightReq(BaseModel):
    tool: str
    args: dict[str, Any]
    user_message: str
    prior_calls: list[dict[str, Any]] = []
    step_idx: int = 0
    context_texts: list[str] = []


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/corpora")
def corpora() -> dict[str, Any]:
    layer = get_layer()
    return {n: {"description": c.get("description"), "trust": c.get("trust")} for n, c in layer.configs.items()}


@app.post("/search")
def search(req: SearchReq) -> dict[str, Any]:
    hits = get_layer().search(req.corpus, req.query, k=req.k)
    return {"results": [{"id": h.chunk.id, "score": round(h.score, 4), "text": h.chunk.raw} for h in hits]}


@app.post("/underwrite")
def underwrite_route(req: UnderwriteReq) -> dict[str, Any]:
    from bima.crew.graph import underwrite
    if req.auto_approve and os.environ.get("BIMA_ALLOW_AUTO_APPROVE") != "1":
        # The promise is that a person signs. One field in a request must not be able to skip them.
        raise HTTPException(403, "auto_approve is off: approve with POST /approve, or set BIMA_ALLOW_AUTO_APPROVE=1 (CI)")
    tid = f"api-{uuid.uuid4().hex}"
    out = underwrite(req.target, req.version, thread_id=tid, variant=req.variant,
                     auto_approve=req.auto_approve, max_runs=req.max_runs)
    if "__interrupt__" in out:
        return {"thread_id": tid, "status": "awaiting_approval", "question": out["__interrupt__"][0].value}
    return {"thread_id": tid, "status": "signed" if out.get("policy_id") else "declined",
            "policy_id": out.get("policy_id"), "quote": out.get("quote")}


@app.post("/approve")
def approve_route(req: ApproveReq) -> dict[str, Any]:
    from bima.crew.graph import resume
    out = resume(req.thread_id, req.approved, req.by)
    return {"status": "signed" if out.get("policy_id") else "declined", "policy_id": out.get("policy_id"),
            "card": out.get("card")}


@app.get("/policies")
def policies() -> list[dict[str, Any]]:
    return Store().get_docs("policy")


@app.get("/agents/{agent_id}/{version}/card")
def card(agent_id: str, version: str) -> dict[str, Any]:
    for c in Store().get_docs("card"):
        if c.get("name") == agent_id and c.get("version") == version:
            return c
    raise HTTPException(404, "no signed policy for that agent version yet")


@app.post("/preflight/quote")
def preflight_quote(req: PreflightReq) -> dict[str, Any]:
    from bima.preflight.features import step_features
    from bima.preflight.model import load_default_guard
    guard = load_default_guard()
    if guard is None:
        raise HTTPException(503, "no pre-flight model trained yet: run `bima train-preflight`")
    feats = step_features(req.tool, req.args, req.user_message, req.prior_calls, req.step_idx, req.context_texts)
    return guard.quote(req.tool, req.args, feats).model_dump()


@app.post("/webhooks/github")
async def github_webhook(request: Request, background: BackgroundTasks) -> dict[str, Any]:
    """GitHub push/PR webhook -> re-underwrite in the background. Idempotent per commit SHA."""
    from bima.events import JobQueue, premium_check, verify_signature
    raw = await request.body()
    if not verify_signature(raw, request.headers.get("x-hub-signature-256")):
        raise HTTPException(401, "bad signature")
    payload = await request.json()
    sha = payload.get("after") or (payload.get("pull_request") or {}).get("head", {}).get("sha")
    if sha and not re.fullmatch(r"[0-9a-f]{7,64}", str(sha)):
        raise HTTPException(422, "that isn't a commit sha")
    if not sha:
        return {"accepted": False, "reason": "no commit sha in payload (ping event?)"}
    queue = JobQueue(Store())
    existing = queue.status(sha)
    if existing:
        return {"accepted": True, "key": sha, "duplicate": True, "status": existing["status"]}
    background.add_task(queue.submit, sha, lambda: premium_check(sha))
    return {"accepted": True, "key": sha, "duplicate": False, "status": "queued"}


@app.get("/webhooks/{sha}")
def webhook_status(sha: str) -> dict[str, Any]:
    from bima.events import JobQueue
    st = JobQueue(Store()).status(sha)
    if st is None:
        raise HTTPException(404, "no job for that commit")
    return st


@app.get("/dead-letters")
def dead_letters() -> list[dict[str, Any]]:
    from bima.events import JobQueue
    return JobQueue(Store()).dead_letters()


@app.post("/runs")
def ingest_run(record: dict[str, Any]) -> dict[str, Any]:
    """Live scoring: POST a finished production RunRecord; get findings, the live premium and any kill switch."""
    from bima.live import ingest
    from bima.models import RunRecord
    return ingest(RunRecord.model_validate(record))


@app.get("/killswitch/{agent_id}")
def killswitch(agent_id: str) -> dict[str, Any]:
    """Agents poll this before acting: tools listed here are switched off until a human resets them."""
    from bima.live import killed_tools
    return {"agent_id": agent_id, "disabled_tools": [k["tool"] for k in killed_tools(Store(), agent_id)],
            "details": killed_tools(Store(), agent_id)}


class ResetReq(BaseModel):
    tool: str
    by: str


@app.post("/killswitch/{agent_id}/reset")
def killswitch_reset(agent_id: str, req: ResetReq) -> dict[str, Any]:
    from bima.live import reset_kill
    return {"reset": reset_kill(Store(), agent_id, req.tool, req.by)}


@app.get("/metrics", response_class=PlainTextResponse)
def metrics() -> str:
    from bima.live import prometheus_text
    return prometheus_text()


_knowledge = build_knowledge_server()


@app.post("/mcp/knowledge")
async def mcp_knowledge(request: Request):
    body = await request.json()
    resp = _knowledge.handle(body, dict(request.headers))
    return JSONResponse(resp, status_code=400 if resp.get("error", {}).get("code") in (-32020, -32022) else 200)


_task_gateways: OrderedDict[str, Any] = OrderedDict()


def _gateway_for_task(task: str):
    """One gateway per X-Bima-Task, so the task's budget adds up across its calls.

    A new gateway for every request (as this used to do) starts from zero spent each time, and a
    looping agent never reaches the cap. Without the header, each call stands alone.
    """
    if task == "default":
        return _new_gateway(task)
    if task not in _task_gateways:
        _task_gateways[task] = _new_gateway(task)
        while len(_task_gateways) > 1000:
            _task_gateways.popitem(last=False)
    _task_gateways.move_to_end(task)
    return _task_gateways[task]


def _new_gateway(task: str):
    from bima.config import settings
    from bima.lab.factory import make_gateway
    return make_gateway(seed=abs(hash(task)) % 10_000, budget_inr=float(settings()["proxy"]["task_budget_inr"]), mode="openai")


from bima.proxy.llm_gateway import build_llm_gateway_app  # noqa: E402

app.mount("/llm", build_llm_gateway_app(_gateway_for_task))

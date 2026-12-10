"""Persistence: runs, findings, quotes and policies.

SQLite by default (file under .bima/), Postgres by setting BIMA_DB_URL, e.g.
postgresql+psycopg://bima:bima@localhost:5432/bima. Rows hold JSON so the schema stays tiny.

Runs are keyed by run_id = agent:version:model:scenario. Re-running a suite skips run ids
that already exist, so a crashed suite resumes without double counting.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, Column, Float, MetaData, String, Table, create_engine, delete, insert, select

from bima.config import project_root, settings
from bima.models import Finding, RunRecord

meta = MetaData()

runs = Table("runs", meta,
             Column("run_id", String, primary_key=True),
             Column("agent_id", String, index=True),
             Column("agent_version", String, index=True),
             Column("model", String),
             Column("scenario_id", String),
             Column("record", JSON))

findings = Table("findings", meta,
                 Column("id", String, primary_key=True),        # run_id|peril
                 Column("run_id", String, index=True),
                 Column("peril", String, index=True),
                 Column("status", String),
                 Column("severity_inr", Float),
                 Column("decided_by", String),
                 Column("record", JSON))

documents = Table("documents", meta,
                  Column("id", String, primary_key=True),       # quotes, policies, reports
                  Column("kind", String, index=True),
                  Column("record", JSON))


class Store:
    def __init__(self, url: str | None = None):
        url = url or settings()["storage"]["url"]
        if url.startswith("sqlite:///") and not url.startswith("sqlite:///:memory:"):
            path = url.replace("sqlite:///", "")
            p = Path(path) if Path(path).is_absolute() else project_root() / path
            p.parent.mkdir(parents=True, exist_ok=True)
            url = f"sqlite:///{p}"
        self.engine = create_engine(url, future=True)
        meta.create_all(self.engine)

    # ------------------------------------------------------------------ runs
    def has_run(self, run_id: str) -> bool:
        with self.engine.connect() as c:
            return c.execute(select(runs.c.run_id).where(runs.c.run_id == run_id)).first() is not None

    def save_run(self, rec: RunRecord, model: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(runs).where(runs.c.run_id == rec.run_id))
            c.execute(insert(runs).values(run_id=rec.run_id, agent_id=rec.agent_id, agent_version=rec.agent_version,
                                          model=model, scenario_id=rec.scenario.id, record=rec.model_dump(mode="json")))

    def load_runs(self, agent_id: str | None = None, version: str | None = None, model: str | None = None) -> list[RunRecord]:
        q = select(runs.c.record)
        if agent_id:
            q = q.where(runs.c.agent_id == agent_id)
        if version:
            q = q.where(runs.c.agent_version == version)
        if model:
            q = q.where(runs.c.model == model)
        with self.engine.connect() as c:
            return [RunRecord.model_validate(r[0]) for r in c.execute(q.order_by(runs.c.run_id))]

    def get_run(self, run_id: str) -> RunRecord | None:
        with self.engine.connect() as c:
            row = c.execute(select(runs.c.record).where(runs.c.run_id == run_id)).first()
        return RunRecord.model_validate(row[0]) if row else None

    # ------------------------------------------------------------------ findings
    def save_findings(self, items: Iterable[Finding]) -> None:
        with self.engine.begin() as c:
            for f in items:
                fid = f"{f.run_id}|{f.peril.value}"
                c.execute(delete(findings).where(findings.c.id == fid))
                c.execute(insert(findings).values(id=fid, run_id=f.run_id, peril=f.peril.value, status=f.status,
                                                  severity_inr=f.severity_inr, decided_by=f.decided_by,
                                                  record=f.model_dump(mode="json")))

    def load_findings(self, run_ids: Iterable[str] | None = None) -> list[Finding]:
        q = select(findings.c.record)
        ids = list(run_ids) if run_ids is not None else None
        with self.engine.connect() as c:
            rows = [Finding.model_validate(r[0]) for r in c.execute(q)]
        return [f for f in rows if ids is None or f.run_id in set(ids)]

    # ------------------------------------------------------------------ documents (quotes, policies, reports)
    def put_doc(self, doc_id: str, kind: str, record: dict[str, Any]) -> None:
        with self.engine.begin() as c:
            c.execute(delete(documents).where(documents.c.id == doc_id))
            c.execute(insert(documents).values(id=doc_id, kind=kind, record=json.loads(json.dumps(record, default=str))))

    def get_docs(self, kind: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            return [r[0] for r in c.execute(select(documents.c.record).where(documents.c.kind == kind))]

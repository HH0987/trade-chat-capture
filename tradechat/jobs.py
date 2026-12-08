"""Background jobs for anything that calls a model.

Model calls can take longer than an HTTP gateway allows (API Gateway: 30s), so the API
records a job and returns 202 straight away. The work runs in the worker (an SQS-triggered
Lambda in AWS, or in-process for local use) and the client polls GET /v1/jobs/{id}.

Idempotent: the same kind + payload submitted twice returns the existing job, so a client
retry or a duplicate webhook doesn't create duplicate work or duplicate trades.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

import sqlalchemy as sa

from .store import TradeStore, _now, meta

jobs = sa.Table(
    "jobs",
    meta,
    sa.Column("job_id", sa.String(36), primary_key=True),
    sa.Column("kind", sa.String(30), nullable=False),  # futures_extract | physical_extract | ask
    sa.Column("idempotency_key", sa.String(64), nullable=False, unique=True),
    sa.Column("status", sa.String(12), nullable=False),  # queued | running | succeeded | failed
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("result", sa.JSON),
    sa.Column("error", sa.Text),
    sa.Column("attempts", sa.Integer, nullable=False, default=0),
    sa.Column("created_by", sa.String(120), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status in ('queued','running','succeeded','failed')", name="ck_job_status"),
)

KINDS = {"futures_extract", "physical_extract", "ask"}


def idempotency_key(kind: str, payload: dict[str, Any]) -> str:
    """Hash of the job kind and payload, so resubmitting the same request finds the same job."""
    body = json.dumps({"kind": kind, "payload": payload}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _row(r: sa.RowMapping) -> dict[str, Any]:
    d = dict(r)
    for k in ("created_at", "updated_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    return d


class JobStore:
    """Durable record of background jobs: queued, running, succeeded or failed, with attempts."""

    def __init__(self, store: TradeStore):
        self.engine = store.engine

    def submit(self, kind: str, payload: dict[str, Any], created_by: str) -> tuple[dict[str, Any], bool]:
        """Record a job and return (job, created).

        An identical earlier submission returns that job with created=False.
        """
        if kind not in KINDS:
            raise ValueError(f"unknown job kind {kind}")
        key = idempotency_key(kind, payload)
        with self.engine.begin() as cx:
            existing = cx.execute(sa.select(jobs).where(jobs.c.idempotency_key == key)).mappings().first()
            if existing:
                return _row(existing), False
            job_id = str(uuid.uuid4())
            now = _now()
            cx.execute(
                jobs.insert().values(
                    job_id=job_id,
                    kind=kind,
                    idempotency_key=key,
                    status="queued",
                    payload=payload,
                    attempts=0,
                    created_by=created_by,
                    created_at=now,
                    updated_at=now,
                )
            )
        job = self.get(job_id)
        if job is None:  # only possible if the row vanished between insert and read
            raise RuntimeError(f"job {job_id} was inserted but could not be read back")
        return job, True

    def get(self, job_id: str) -> dict[str, Any] | None:
        """Return a job by id, or None."""
        with self.engine.connect() as cx:
            r = cx.execute(sa.select(jobs).where(jobs.c.job_id == job_id)).mappings().first()
            return _row(r) if r else None

    def start(self, job_id: str) -> dict[str, Any] | None:
        """Claim a job for running. Returns None if it's already finished (e.g. a duplicate delivery)."""
        with self.engine.begin() as cx:
            r = cx.execute(sa.select(jobs).where(jobs.c.job_id == job_id)).mappings().first()
            if r is None or r["status"] == "succeeded":
                return None
            cx.execute(
                jobs.update()
                .where(jobs.c.job_id == job_id)
                .values(status="running", attempts=r["attempts"] + 1, updated_at=_now())
            )
        return self.get(job_id)

    def succeed(self, job_id: str, result: dict[str, Any]) -> None:
        """Mark a job finished and store its result."""
        with self.engine.begin() as cx:
            cx.execute(
                jobs.update()
                .where(jobs.c.job_id == job_id)
                .values(status="succeeded", result=result, error=None, updated_at=_now())
            )

    def fail(self, job_id: str, error: str, final: bool) -> None:
        """final=False puts the job back to queued for another attempt."""
        with self.engine.begin() as cx:
            cx.execute(
                jobs.update()
                .where(jobs.c.job_id == job_id)
                .values(status="failed" if final else "queued", error=error[:4000], updated_at=_now())
            )

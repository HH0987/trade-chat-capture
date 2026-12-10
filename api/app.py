"""HTTP API for the desk. All routes except /health and /ready need a bearer token (see api/auth.py).

Anything that calls a model runs as a background job:
  POST /v1/jobs/futures-extract     {chat, engine}     -> 202 {job}
  POST /v1/jobs/physical-extract    {thread, engine}   -> 202 {job}
  POST /v1/jobs/ask                 {question}         -> 202 {job}
  GET  /v1/jobs/{job_id}                               -> status, result or error
Submitting the same payload again returns the existing job (200), so retries are safe.

The book and review workflow (confirm/reject need middle_office and the version you reviewed):
  GET  /v1/trades                   ?state=&product=&counterparty=
  GET  /v1/trades/{id}                (+ /history)
  POST /v1/trades/{id}/confirm      {version}
  POST /v1/trades/{id}/reject       {version, reason}
  GET  /v1/physical-deals           ?state=
  GET  /v1/physical-deals/{id}      (+ /history, /confirm, /reject as above)
  GET  /v1/reconcile                book vs exchange clearing confirms

Source documents and search:
  GET  /v1/documents/{doc_id}       the chat or thread as received, and what was booked from it
  GET  /v1/search                   ?q=&k=&kind=&counterparty=   hybrid search over all documents
  GET  /v1/topics                   desk topics, how many conversations carry each, coverage
  GET  /v1/topics/{topic}           every conversation with that topic (complete, unlike search)
  GET  /v1/reports/daily.xlsx       the daily book report (middle office)
  GET  /v1/flags                    what each review flag means
  GET  /v1/me                       who the token belongs to, and their roles

Review screen (static page; it calls the routes above with the user's token):
  GET  /review/

Run locally:   TRADECHAT_AUTH_MODE=none uvicorn api.app:app   (dev only)
Lambda:        handler = api.app.handler
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import sqlalchemy as sa
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from mangum import Mangum
from pydantic import BaseModel, Field

from api.auth import Principal, current_user, require
from tradechat import book, telemetry
from tradechat.documents import MAX_K, DocumentStore, SearchMode
from tradechat.flag_text import FLAG_TEXT
from tradechat.jobs import JobStore
from tradechat.logs import request_id, setup_logging
from tradechat.physical.schema import Thread as PhysicalThread
from tradechat.physical.store import PhysicalStore
from tradechat.queue import enqueue
from tradechat.reports import daily_report
from tradechat.schema import Chat
from tradechat.settings import settings
from tradechat.store import ConflictError, SegregationError, TradeStore
from tradechat.tagging import TOPICS, TagStore

settings()  # fail at import, not on the first request, if configuration is invalid
setup_logging()
telemetry.setup_tracing("tradechat-api")  # on when OTEL_EXPORTER_OTLP_ENDPOINT is set
log = logging.getLogger("tradechat.api")

app = FastAPI(title="Trade chat capture", version="0.5.0")
telemetry.instrument_app(app)


@lru_cache(maxsize=1)
def _default_store() -> TradeStore:
    """One connection pool per process, created on first use."""
    return TradeStore()


def get_store() -> TradeStore:
    """FastAPI dependency for the database. Tests replace it via ``app.dependency_overrides``."""
    return _default_store()


StoreDep = Annotated[TradeStore, Depends(get_store)]
AnyUser = Annotated[Principal, Depends(current_user)]
Submitter = Annotated[Principal, Depends(require("trader", "middle_office", "service"))]
MiddleOffice = Annotated[Principal, Depends(require("middle_office"))]


# ---------------------------------------------------------------- middleware and errors

REVIEW_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
MAX_QUERY_CHARS = 500


@app.middleware("http")
async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Tag every request with an id, reject oversized bodies, and log method, path, status and timing."""
    rid = request.headers.get("x-request-id") or str(uuid.uuid4())
    token = request_id.set(rid)
    t0 = time.monotonic()
    try:
        cl = request.headers.get("content-length")
        if cl and int(cl) > settings().max_payload_chars:
            response: Response = JSONResponse({"detail": "payload too large"}, status_code=413)
        else:
            response = await call_next(request)
        log.info(
            "%s %s -> %s in %.0fms",
            request.method,
            request.url.path,
            response.status_code,
            (time.monotonic() - t0) * 1000,
        )
    finally:
        request_id.reset(token)
    response.headers["x-request-id"] = rid
    if trace_ids := telemetry.ids():  # quote this to find the request's trace in Grafana or Datadog
        response.headers["x-trace-id"] = trace_ids[0]
    response.headers["x-content-type-options"] = "nosniff"
    response.headers["referrer-policy"] = "no-referrer"
    if request.url.path.startswith("/review"):
        # The review page loads nothing from other sites and can't be framed (clickjacking).
        response.headers["content-security-policy"] = REVIEW_CSP
        response.headers["x-frame-options"] = "DENY"
    return response


@app.exception_handler(ConflictError)
async def _conflict(_: Request, e: ConflictError) -> JSONResponse:
    return JSONResponse({"detail": str(e)}, status_code=409)


@app.exception_handler(SegregationError)
async def _segregation(_: Request, e: SegregationError) -> JSONResponse:
    return JSONResponse({"detail": str(e)}, status_code=403)


@app.exception_handler(KeyError)
async def _not_found(_: Request, e: KeyError) -> JSONResponse:
    return JSONResponse({"detail": f"not found: {e.args[0] if e.args else ''}"}, status_code=404)


@app.exception_handler(ValueError)
async def _invalid_state(_: Request, e: ValueError) -> JSONResponse:
    return JSONResponse({"detail": str(e)}, status_code=409)


def check_limits(messages: list[Any]) -> None:
    """Reject a chat or thread with too many or too long messages (413) before it reaches the model."""
    cfg = settings()
    if len(messages) > cfg.max_messages:
        raise HTTPException(413, f"too many messages ({len(messages)} > {cfg.max_messages})")
    long = [i for i, m in enumerate(messages) if len(m.text) > cfg.max_message_chars]
    if long:
        raise HTTPException(413, f"messages {long[:5]} exceed {cfg.max_message_chars} characters")


# ---------------------------------------------------------------- health


@app.get("/health")
def health() -> dict[str, Any]:
    """Liveness: the process is up."""
    return {"ok": True}


@app.get("/ready")
def ready(store: StoreDep) -> dict[str, Any]:
    """Readiness: database reachable, migrations at head, model key configured. 503 if not."""
    from tradechat.mcp_agent import DEFAULT_MODEL, check_model_config
    from tradechat.migrate import current_revision, head_revision

    checks: dict[str, str] = {}
    try:
        with store.engine.connect() as cx:
            cx.execute(sa.text("select 1"))
        checks["database"] = "ok"
        cur, head = current_revision(store.engine), head_revision()
        checks["migrations"] = "ok" if cur == head else f"error: at {cur}, head is {head}"
    except Exception as e:  # noqa: BLE001
        checks["database"] = f"error: {type(e).__name__}"
    try:
        check_model_config(DEFAULT_MODEL)
        checks["model"] = f"ok ({DEFAULT_MODEL})"
    except RuntimeError as e:
        checks["model"] = f"error: {e}"
    if not all(v.startswith("ok") for v in checks.values()):
        raise HTTPException(status_code=503, detail=checks)
    return {"ok": True, **checks}


# ---------------------------------------------------------------- jobs


class FuturesJob(BaseModel):
    """Request body for a futures extraction job: one chat and which extractor to use."""

    chat: Chat
    engine: Literal["agent", "baseline"] = "agent"


class PhysicalJob(BaseModel):
    """Request body for a physical extraction job: one thread and which extractor to use."""

    thread: PhysicalThread
    engine: Literal["agent", "recap"] = "agent"


class AskJob(BaseModel):
    """Request body for a question about the book, answered by the book agent."""

    question: str = Field(min_length=3, max_length=1000)


def _public(job: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in job.items() if k not in ("payload", "idempotency_key")}


def _submit(
    kind: str, payload: dict[str, Any], store: TradeStore, user: Principal, bg: BackgroundTasks, response: Response
) -> dict[str, Any]:
    job, created = JobStore(store).submit(kind, payload, created_by=user.sub)
    if created:
        enqueue(job["job_id"], bg, store)
        response.status_code = 202
    return {"job": _public(job), "created": created}


@app.post("/v1/jobs/futures-extract")
def submit_futures(
    body: FuturesJob,
    bg: BackgroundTasks,
    response: Response,
    store: StoreDep,
    user: Submitter,
) -> dict[str, Any]:
    """Queue a futures chat for extraction. Returns 202 with the job, or 200 if it was already submitted."""
    check_limits(body.chat.messages)
    return _submit("futures_extract", body.model_dump(mode="json"), store, user, bg, response)


@app.post("/v1/jobs/physical-extract")
def submit_physical(
    body: PhysicalJob,
    bg: BackgroundTasks,
    response: Response,
    store: StoreDep,
    user: Submitter,
) -> dict[str, Any]:
    """Queue a physical cargo thread for extraction. Returns 202 with the job, or 200 if already submitted."""
    check_limits(body.thread.messages)
    return _submit("physical_extract", body.model_dump(mode="json"), store, user, bg, response)


@app.post("/v1/jobs/ask")
def submit_ask(body: AskJob, bg: BackgroundTasks, response: Response, store: StoreDep, user: AnyUser) -> dict[str, Any]:
    """Queue a question about the book. Returns 202 with the job, or 200 if already submitted."""
    return _submit("ask", body.model_dump(), store, user, bg, response)


@app.get("/v1/jobs/{job_id}")
def get_job(job_id: str, store: StoreDep, user: AnyUser) -> dict[str, Any]:
    """Return a job's status, and its result or error once finished."""
    job = JobStore(store).get(job_id)
    if job is None:
        raise HTTPException(404, f"no job {job_id}")
    return _public(job)


# ---------------------------------------------------------------- futures book


class Decision(BaseModel):
    """A reviewer's confirm or reject, tied to the version of the record they looked at."""

    version: int = Field(ge=1, description="The version of the ticket you reviewed")
    reason: str | None = Field(default=None, max_length=300)


@app.get("/v1/trades")
def get_trades(
    store: StoreDep,
    user: AnyUser,
    state: str | None = None,
    product: str | None = None,
    counterparty: str | None = None,
) -> list[dict[str, Any]]:
    """List live futures trades, optionally filtered by state, product or counterparty."""
    return book.list_trades(store, product=product, counterparty=counterparty, state=state)


@app.get("/v1/trades/{trade_id}")
def get_trade(trade_id: str, store: StoreDep, user: AnyUser) -> dict[str, Any]:
    """Return one futures trade in any state, with its flags and source chat id."""
    t = store.get(trade_id)
    if t is None:
        raise HTTPException(404, f"no trade {trade_id}")
    return t


@app.get("/v1/trades/{trade_id}/history")
def trade_history(trade_id: str, store: StoreDep, user: AnyUser) -> list[dict[str, Any]]:
    """Every event on a trade (captured, amended, confirmed, rejected) in order."""
    return store.history(trade_id)


@app.post("/v1/trades/{trade_id}/confirm")
def confirm_trade(trade_id: str, d: Decision, store: StoreDep, user: MiddleOffice) -> dict[str, Any]:
    """Confirm a trade. Needs middle office, not the trader who did it, and the current version."""
    store.confirm(trade_id, user.identity, d.version)
    return {"trade_id": trade_id, "history": store.history(trade_id)}


@app.post("/v1/trades/{trade_id}/reject")
def reject_trade(trade_id: str, d: Decision, store: StoreDep, user: MiddleOffice) -> dict[str, Any]:
    """Reject a trade with a reason. Same rules as confirming."""
    store.reject(trade_id, user.identity, d.reason or "", d.version)
    return {"trade_id": trade_id, "history": store.history(trade_id)}


@app.get("/v1/reconcile")
def reconcile(store: StoreDep, user: MiddleOffice) -> dict[str, Any]:
    """Compare the book with exchange clearing confirms and list the breaks."""
    return book.reconcile(store)


# ---------------------------------------------------------------- physical deals


@app.get("/v1/physical-deals")
def list_physical(store: StoreDep, user: AnyUser, state: str | None = None) -> list[dict[str, Any]]:
    """List physical deals, optionally filtered by state."""
    return PhysicalStore(store).deals(state)


@app.get("/v1/physical-deals/{deal_id}")
def get_physical(deal_id: str, store: StoreDep, user: AnyUser) -> dict[str, Any]:
    """Return one physical deal with its terms, flags and state."""
    d = PhysicalStore(store).get(deal_id)
    if d is None:
        raise HTTPException(404, f"no deal {deal_id}")
    return d


@app.get("/v1/physical-deals/{deal_id}/history")
def physical_history(deal_id: str, store: StoreDep, user: AnyUser) -> list[dict[str, Any]]:
    """Every event on a physical deal in order."""
    return PhysicalStore(store).history(deal_id)


@app.post("/v1/physical-deals/{deal_id}/confirm")
def confirm_physical(deal_id: str, d: Decision, store: StoreDep, user: MiddleOffice) -> dict[str, Any]:
    """Confirm a physical deal. Needs middle office, the current version, and no open subjects."""
    ps = PhysicalStore(store)
    ps.confirm(deal_id, user.identity, d.version)
    return {"deal_id": deal_id, "history": ps.history(deal_id)}


@app.post("/v1/physical-deals/{deal_id}/reject")
def reject_physical(deal_id: str, d: Decision, store: StoreDep, user: MiddleOffice) -> dict[str, Any]:
    """Reject a physical deal with a reason."""
    ps = PhysicalStore(store)
    ps.reject(deal_id, user.identity, d.reason or "", d.version)
    return {"deal_id": deal_id, "history": ps.history(deal_id)}


# ---------------------------------------------------------------- documents and search


@app.get("/v1/documents/{doc_id}")
def get_document(doc_id: str, store: StoreDep, user: AnyUser) -> dict[str, Any]:
    """Return a chat or thread as it was received, with the trade or deal booked from it."""
    doc = DocumentStore(store).get(doc_id)
    if doc is None:
        raise HTTPException(404, f"no document {doc_id}")
    doc["topics"] = TagStore(store).tags(doc_id)
    return doc


@app.get("/v1/topics")
def list_topics(store: StoreDep, user: AnyUser) -> dict[str, Any]:
    """List the topics conversations are tagged with, how many carry each, and how many were checked."""
    ts = TagStore(store)
    counts = ts.counts()
    return {
        "topics": [{"topic": t, "definition": d, "count": counts[t]} for t, d in TOPICS.items()],
        "coverage": ts.coverage(),
    }


@app.get("/v1/topics/{topic}")
def conversations_by_topic(
    topic: str, store: StoreDep, user: AnyUser, counterparty: str | None = None
) -> dict[str, Any]:
    """Every conversation tagged with the topic (a complete list, unlike search), with coverage."""
    if topic not in TOPICS:
        raise HTTPException(404, f"unknown topic {topic}; topics: {', '.join(TOPICS)}")
    return TagStore(store).by_topic(topic, counterparty)


@app.get("/v1/search")
def search_documents(
    store: StoreDep,
    user: AnyUser,
    q: Annotated[str, Query(min_length=2, max_length=MAX_QUERY_CHARS)],
    k: Annotated[int, Query(ge=1, le=MAX_K)] = 5,
    kind: Literal["futures_chat", "physical_thread"] | None = None,
    counterparty: str | None = None,
    mode: SearchMode = "hybrid",
) -> dict[str, Any]:
    """Search every stored chat and thread by meaning and by exact words."""
    try:
        hits = DocumentStore(store).search(q, k, kind, counterparty, mode)
    except RuntimeError as e:  # embedding model not configured or unavailable
        raise HTTPException(503, f"search unavailable: {e}") from e
    return {"query": q, "results": hits}


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@app.get("/v1/reports/daily.xlsx")
def daily_report_xlsx(store: StoreDep, user: MiddleOffice) -> Response:
    """Download today's book report: summary, positions grid, trade P&L, breaks, review queue."""
    today = date.today().isoformat()
    return Response(
        daily_report(store),
        media_type=XLSX,
        headers={"content-disposition": f'attachment; filename="book_{today}.xlsx"'},
    )


@app.get("/v1/flags")
def flag_meanings(user: AnyUser) -> dict[str, str]:
    """Return what each review flag means, for the review screen."""
    return FLAG_TEXT


@app.get("/v1/me")
def me(user: AnyUser) -> dict[str, Any]:
    """Who the token belongs to, so the review screen shows only the actions they may take."""
    return {"sub": user.sub, "roles": sorted(user.roles), "chat_handle": user.chat_handle}


# ---------------------------------------------------------------- review screen

STATIC = Path(__file__).parent / "static"


@app.get("/review", include_in_schema=False)
def review_redirect() -> RedirectResponse:
    """Send /review to /review/ so the page's relative links resolve."""
    return RedirectResponse("/review/")


app.mount("/review", StaticFiles(directory=STATIC, html=True), name="review")

_mangum = Mangum(app, lifespan="off")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Lambda entry point: serve the request, then send its spans before Lambda freezes the process."""
    try:
        return dict(_mangum(event, context))
    finally:
        telemetry.flush()

"""HTTP API for the desk.

POST /extract           chat -> ticket + flags (and, with store=true, written to the book as "inferred")
GET  /trades            the live book; ?state=inferred for the review queue
POST /trades/{id}/confirm, /trades/{id}/reject   a person approves or rejects a ticket
GET  /trades/{id}/history                        every event on a trade
GET  /reconcile         book vs exchange clearing confirms
POST /ask               plain-English question about the book, answered by the agent

Local:   uvicorn api.app:app --reload
Lambda:  handler = api.app.handler (container image, see infra/template.yaml)

Set API_TOKEN to require an x-api-token header (do this before exposing it; every agent
call spends model tokens).
"""
from __future__ import annotations

import os
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from mangum import Mangum
from pydantic import BaseModel

from tradechat import baseline, book
from tradechat.physical.schema import Thread as PhysicalThread
from tradechat.schema import Chat, TradeTicket
from tradechat.store import SegregationError, TradeStore
from tradechat.validate import validate

app = FastAPI(title="Trade chat capture", version="0.1.0")
_agent = None
_book_agent = None
_store: TradeStore | None = None


def get_store() -> TradeStore:
    global _store
    if _store is None:
        _store = TradeStore()
        _store.create()
    return _store


class ExtractResponse(BaseModel):
    engine: str
    ticket: TradeTicket
    flags: list[dict]
    needs_review: bool
    tool_calls: list[str] = []
    trade_id: str | None = None


def _check_token(token: str | None) -> None:
    expected = os.environ.get("API_TOKEN")
    if expected and token != expected:
        raise HTTPException(status_code=401, detail="bad or missing x-api-token")


@app.get("/health")
def health() -> dict:
    """Liveness: the process is up."""
    return {"ok": True}


@app.get("/ready")
def ready() -> dict:
    """Readiness: database reachable and a model key configured. 503 if not."""
    import sqlalchemy as sa

    from tradechat.mcp_agent import DEFAULT_MODEL, check_model_config
    checks = {}
    try:
        with get_store().engine.connect() as cx:
            cx.execute(sa.text("select 1"))
        checks["database"] = "ok"
    except Exception as e:  # noqa: BLE001
        checks["database"] = f"error: {type(e).__name__}"
    try:
        check_model_config(DEFAULT_MODEL)
        checks["model"] = f"ok ({DEFAULT_MODEL})"
    except RuntimeError as e:
        checks["model"] = f"error: {e}"
    ok = all(v.startswith("ok") for v in checks.values())
    if not ok:
        raise HTTPException(status_code=503, detail=checks)
    return {"ok": True, **checks}


@app.post("/extract", response_model=ExtractResponse)
async def extract(
    chat: Chat,
    engine: Literal["agent", "baseline"] = "agent",
    store: bool = False,
    x_api_token: str | None = Header(default=None),
) -> ExtractResponse:
    _check_token(x_api_token)
    meta: dict = {}
    if engine == "baseline":
        ticket = baseline.extract(chat)
    else:
        global _agent
        if _agent is None:
            from tradechat.agent import TicketAgent
            _agent = TicketAgent()
        try:
            ticket, meta = await _agent.extract(chat)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"agent failed: {type(e).__name__}: {e}")
    flags = validate(ticket)
    actor = _agent.actor if engine == "agent" else engine
    trade_id = (get_store().record_capture(chat.chat_id, chat.trade_date, chat.our_trader, ticket, flags, actor)
                if store else None)
    return ExtractResponse(engine=engine, ticket=ticket, flags=flags, needs_review=bool(flags),
                           tool_calls=meta.get("tool_calls", []), trade_id=trade_id)


_physical_agent = None


@app.post("/extract/physical")
async def extract_physical(thread: PhysicalThread, engine: Literal["agent", "recap"] = "agent",
                           x_api_token: str | None = Header(default=None)) -> dict:
    """A physical cargo negotiation (chat + emails) -> deal, flags, and whether it can be auto-booked."""
    _check_token(x_api_token)
    from tradechat.physical.routing import assess
    from tradechat.physical.recap_parser import parse_recap
    from tradechat.physical.schema import DealStatus, PhysicalDeal, PhysicalExtraction
    from tradechat.physical.validate import enrich
    meta: dict = {"tool_calls": []}
    if engine == "recap":
        d = parse_recap(thread)
        x = PhysicalExtraction(deal=enrich(d) if d else PhysicalDeal(status=DealStatus.NOT_AGREED))
    else:
        global _physical_agent
        if _physical_agent is None:
            from tradechat.physical.agent import PhysicalAgent
            _physical_agent = PhysicalAgent()
        try:
            x, meta = await _physical_agent.extract(thread)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"agent failed: {type(e).__name__}: {e}")
    a = assess(thread, x, engine == "agent", engine)
    return {"engine": engine, "deal": x.deal.model_dump(mode="json"), "evidence": [e.model_dump() for e in x.evidence],
            "flags": a["flags"], "auto_book": a["auto_two"], "tool_calls": meta["tool_calls"]}


class Decision(BaseModel):
    # In production the user comes from the SSO token, not the request body.
    user: str
    version: int  # the version of the ticket the person reviewed
    reason: str | None = None


@app.get("/trades")
def get_trades(state: str | None = None, product: str | None = None, counterparty: str | None = None,
               x_api_token: str | None = Header(default=None)) -> list[dict]:
    _check_token(x_api_token)
    return book.list_trades(get_store(), product=product, counterparty=counterparty, state=state)


@app.post("/trades/{trade_id}/confirm")
def confirm(trade_id: str, d: Decision, x_api_token: str | None = Header(default=None)) -> dict:
    _check_token(x_api_token)
    return _decide(lambda: get_store().confirm(trade_id, d.user, d.version), trade_id)


@app.post("/trades/{trade_id}/reject")
def reject(trade_id: str, d: Decision, x_api_token: str | None = Header(default=None)) -> dict:
    _check_token(x_api_token)
    return _decide(lambda: get_store().reject(trade_id, d.user, d.reason or "", d.version), trade_id)


def _decide(fn, trade_id: str) -> dict:
    try:
        fn()
    except KeyError:
        raise HTTPException(404, f"no trade {trade_id}")
    except SegregationError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:  # includes ConflictError: ticket changed since it was reviewed
        raise HTTPException(409, str(e))
    return {"trade_id": trade_id, "history": get_store().history(trade_id)}


@app.get("/trades/{trade_id}/history")
def history(trade_id: str, x_api_token: str | None = Header(default=None)) -> list[dict]:
    _check_token(x_api_token)
    return get_store().history(trade_id)


@app.get("/reconcile")
def reconcile(x_api_token: str | None = Header(default=None)) -> dict:
    _check_token(x_api_token)
    return book.reconcile(get_store())


class Question(BaseModel):
    question: str


@app.post("/ask")
async def ask(q: Question, x_api_token: str | None = Header(default=None)) -> dict:
    _check_token(x_api_token)
    global _book_agent
    if _book_agent is None:
        from tradechat.ask import BookAgent
        _book_agent = BookAgent(db_url=str(get_store().engine.url.render_as_string(hide_password=False)))
    try:
        ans, meta = await _book_agent.ask(q.question)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"agent failed: {type(e).__name__}: {e}")
    return {**ans.model_dump(), "tool_calls": meta["tool_calls"]}


handler = Mangum(app, lifespan="off")

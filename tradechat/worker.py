"""Runs one job: extraction or a question, then writes the outcome to the book.

Used two ways:
- AWS: api/worker_lambda.py receives SQS messages and calls process_job for each.
- Local/dev (TRADECHAT_JOB_MODE=inline): the API schedules process_job in-process.

Failure handling: an attempt that raises is recorded; if attempts remain the job goes back
to "queued" and the exception propagates so SQS redelivers it (after the visibility timeout);
on the last attempt the job is marked failed, and SQS's own redrive moves the message to the
dead-letter queue.
"""

from __future__ import annotations

import logging
from typing import Any

from . import telemetry
from .coordination import job_lock
from .documents import DocumentStore
from .jobs import JobStore
from .physical.schema import DealStatus, PhysicalDeal, PhysicalExtraction
from .physical.schema import Thread as PhysicalThread
from .physical.store import PhysicalStore
from .schema import Chat
from .settings import settings
from .store import TradeStore
from .tagging import tag_documents
from .validate import validate

log = logging.getLogger("tradechat.worker")


def _tag_quietly(store: TradeStore, doc_id: str) -> None:
    """Tag a new thread by topic. Failure must not fail the booking; `tagging tag` backfills."""
    try:
        stats = tag_documents(store, [doc_id], settings().tag_engine)
        if stats.get("failed"):
            log.warning("could not tag %s; run `python -m tradechat.tagging tag`", doc_id)
    except Exception:  # noqa: BLE001
        log.warning("could not tag %s; run `python -m tradechat.tagging tag`", doc_id, exc_info=True)


def _index_quietly(store: TradeStore, doc_id: str) -> None:
    """Embed a new document for search. Failure (no key, quota) must not fail the booking."""
    try:
        DocumentStore(store).index([doc_id])
    except Exception:  # noqa: BLE001  any embedding failure; `documents index` backfills later
        log.warning("could not index %s for search; run `python -m tradechat.documents index`", doc_id, exc_info=True)


async def _futures(store: TradeStore, payload: dict[str, Any]) -> dict[str, Any]:
    chat = Chat.model_validate(payload["chat"])
    DocumentStore(store).save_chat(chat)  # kept as received, whatever happens next
    meta: dict[str, Any] = {}
    if payload.get("engine") == "baseline":
        from .baseline import extract

        ticket, actor = extract(chat), "baseline"
    else:
        from .agent import TicketReader

        agent = TicketReader()
        ticket, meta = await agent.extract(chat)
        actor = agent.actor
    flags = validate(ticket)
    trade_id = store.record_capture(chat.chat_id, chat.trade_date, chat.our_trader, ticket, flags, actor)
    _index_quietly(store, chat.chat_id)
    return {
        "trade_id": trade_id,
        "ticket": ticket.model_dump(mode="json"),
        "flags": flags,
        "needs_review": bool(flags),
        "usage": meta,
    }


async def _physical(store: TradeStore, payload: dict[str, Any]) -> dict[str, Any]:
    from .physical.recap_parser import parse_recap
    from .physical.routing import assess
    from .physical.validate import enrich

    thread = PhysicalThread.model_validate(payload["thread"])
    DocumentStore(store).save_thread(thread)
    engine = payload.get("engine", "agent")
    meta: dict[str, Any] = {}
    if engine == "recap":
        d = parse_recap(thread)
        x = PhysicalExtraction(deal=enrich(d) if d else PhysicalDeal(status=DealStatus.NOT_AGREED))
        actor = "recap-parser"
    else:
        from .physical.agent import PhysicalReader

        agent = PhysicalReader()
        x, meta = await agent.extract(thread)
        actor = agent.actor
    a = assess(thread, x, engine == "agent", engine)
    deal_id = PhysicalStore(store).record(
        thread.thread_id,
        str(thread.trade_date),
        thread.our_trader,
        x,
        a["details"],
        a["auto_two"],
        actor,
        auto_confirm=settings().auto_confirm_two_source,
    )
    _index_quietly(store, thread.thread_id)
    _tag_quietly(store, thread.thread_id)
    return {
        "deal_id": deal_id,
        "deal": x.deal.model_dump(mode="json"),
        "evidence": [e.model_dump() for e in x.evidence],
        "flags": a["details"],
        "auto_book_eligible": a["auto_two"],
        "usage": meta,
    }


async def _ask(store: TradeStore, payload: dict[str, Any]) -> dict[str, Any]:
    from .ask import BookAgent

    url = store.engine.url.render_as_string(hide_password=False)
    ans, meta = await BookAgent(db_url=url).ask(payload["question"])
    return {**ans.model_dump(), "usage": meta}


HANDLERS = {"futures_extract": _futures, "physical_extract": _physical, "ask": _ask}


async def process_job(
    job_id: str, store: TradeStore | None = None, trace_headers: dict[str, str] | None = None
) -> dict[str, Any] | None:
    """Run one job: claim it, call its handler, and record the result or the error.

    trace_headers continue the trace of the request that queued the job, so the API call and
    the work it caused show up as one trace.
    """
    with telemetry.continued(trace_headers), telemetry.span("job", **{"tradechat.job.id": job_id}) as s:
        try:
            out = await _process_job(job_id, store, s)
        except Exception as e:
            telemetry.mark_error(s, e)
            raise
        if out is not None:
            telemetry.set_attributes(s, **{"tradechat.job.status": out.get("status")})
        return out


async def _process_job(job_id: str, store: TradeStore | None, s: Any) -> dict[str, Any] | None:
    store = store or TradeStore()
    js = JobStore(store)
    with job_lock(job_id) as mine:
        if not mine:  # a duplicate delivery while another worker is on it
            log.info("job %s is running on another worker; skipping", job_id)
            telemetry.set_attributes(s, **{"tradechat.job.skipped": "locked by another worker"})
            return None
        job = js.start(job_id)
        if job is None:
            log.info("job %s already finished or unknown; skipping", job_id)
            return None
        log.info("job %s (%s) attempt %d", job_id, job["kind"], job["attempts"])
        s.update_name(f"job {job['kind']}")
        telemetry.set_attributes(s, **{"tradechat.job.kind": job["kind"], "tradechat.job.attempt": job["attempts"]})
        try:
            result = await HANDLERS[job["kind"]](store, job["payload"])
        except Exception as e:
            final = job["attempts"] >= settings().job_max_attempts
            js.fail(job_id, f"{type(e).__name__}: {e}", final=final)
            log.warning("job %s attempt %d failed (final=%s): %s", job_id, job["attempts"], final, str(e)[:300])
            if not final:
                raise
            return js.get(job_id)
        js.succeed(job_id, result)
        log.info("job %s succeeded", job_id)
        return js.get(job_id)


async def process_job_with_retries(
    job_id: str, store: TradeStore | None = None, trace_headers: dict[str, str] | None = None
) -> dict[str, Any] | None:
    """In-process mode: retry up to the attempt limit (SQS does this in AWS).

    The loop is bounded on its own count, so an error raised before the job's attempt
    counter moves (e.g. the database is unreachable) can't spin forever.
    """
    limit = settings().job_max_attempts
    for i in range(limit):
        try:
            return await process_job(job_id, store, trace_headers)
        except Exception:  # noqa: BLE001 - recorded on the job where possible
            log.warning("job %s: in-process attempt %d/%d raised", job_id, i + 1, limit, exc_info=True)
    return None

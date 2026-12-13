"""Tracing: one connected trace from the API request, across the queue, through the job.

Spans go to an in-memory exporter here; CI also sends them to a real Grafana Tempo and reads
the trace back (scripts/check_tempo.py).
"""

import json
import logging
from pathlib import Path

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.test_api import CHAT, TRADER
from tradechat import telemetry

ROOT = Path(__file__).resolve().parent.parent
EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def tracing():
    # One tracer provider per process; tests after this module keep it, which only adds spans.
    telemetry.setup_tracing("tradechat-test", exporter=EXPORTER)
    yield


@pytest.fixture
def spans():
    EXPORTER.clear()
    return EXPORTER


def test_request_and_its_job_are_one_trace(client, spans):
    import api.app as appmod

    telemetry.instrument_app(appmod.app)
    r = client.post("/v1/jobs/futures-extract", json={"chat": CHAT, "engine": "baseline"}, headers=TRADER)
    assert r.status_code == 202
    done = spans.get_finished_spans()
    by_name = {s.name: s for s in done}
    request = next(s for s in done if s.name.startswith("POST /v1/jobs/futures-extract") and s.parent is None)
    job = by_name["job futures_extract"]
    assert job.context.trace_id == request.context.trace_id  # the worker's work joins the request's trace
    assert r.headers["x-trace-id"] == format(request.context.trace_id, "032x")
    assert job.attributes["tradechat.job.kind"] == "futures_extract"
    assert job.attributes["tradechat.job.status"] == "succeeded"
    assert any(s.attributes.get("db.system.name", s.attributes.get("db.system")) for s in done)  # SQL is traced
    assert "document.embed" in by_name  # the chat was indexed inside the job
    assert by_name["document.embed"].context.trace_id == request.context.trace_id


def test_trace_context_survives_the_queue(spans):
    with telemetry.span("api request") as parent:
        headers = telemetry.carrier()  # what goes in the SQS message body
    assert "traceparent" in headers
    with telemetry.continued(headers), telemetry.span("worker job") as child:
        pass
    assert child.context.trace_id == parent.context.trace_id
    assert child.parent.span_id == parent.context.span_id


def test_model_calls_become_gen_ai_spans(spans):
    import asyncio

    from pydantic_ai.models.test import TestModel

    from tests.test_agent_loop import CHAT, READING
    from tradechat.agent import TicketReader

    asyncio.run(TicketReader(model=TestModel(custom_output_args=READING)).extract(CHAT))
    names = [s.name for s in spans.get_finished_spans()]
    assert names.count("invoke_agent TicketReader") == 1, names  # one span for the read ...
    chat = [s for s in spans.get_finished_spans() if s.name.startswith("chat ")]
    assert len(chat) == 1, names  # ... holding exactly one model call
    assert any(k.startswith("gen_ai.usage") for k in chat[0].attributes)


def test_log_lines_carry_the_trace_id(spans):
    from tradechat.logs import JsonFormatter

    with telemetry.span("work") as s:
        record = logging.LogRecord("tradechat.x", logging.INFO, __file__, 1, "hello", None, None)
        line = json.loads(JsonFormatter().format(record))
    assert line["trace_id"] == format(s.context.trace_id, "032x")
    assert "trace_id" not in json.loads(JsonFormatter().format(record))  # outside a span: none


def test_reconcile_and_search_report_what_they_did(spans, tmp_path):
    from tradechat.book import reconcile
    from tradechat.documents import DocumentStore
    from tradechat.embeddings import HashEmbedder
    from tradechat.physical.schema import Thread
    from tradechat.store import TradeStore

    s = TradeStore(f"sqlite:///{tmp_path}/r.db")
    s.reset()
    reconcile(s)
    docs = DocumentStore(s, HashEmbedder())
    docs.save_thread(
        Thread.model_validate(json.loads(open(ROOT / "data" / "physical_test.jsonl").readline())["thread"])
    )
    docs.index()
    docs.search("cargo", k=3, mode="words")
    by_name = {sp.name: sp for sp in spans.get_finished_spans()}
    assert by_name["reconcile"].attributes["tradechat.recon.matched"] == 0
    assert by_name["document.search"].attributes["tradechat.search.mode"] == "words"
    assert by_name["document.search"].attributes["tradechat.search.results"] == 1

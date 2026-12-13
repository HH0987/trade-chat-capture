"""Tracing with OpenTelemetry: one trace from the HTTP request to the last model call.

A trace is the story of one piece of work, as a tree of timed steps (spans):

    POST /v1/jobs/physical-extract                    API, 40 ms
      SELECT / INSERT ...                             database
    job physical_extract                              worker, 21 s (same trace, across SQS)
      invoke_agent PhysicalAgent
        chat gemini-3.5-flash-lite                    tokens in/out, tools chosen
        execute_tool check_deal
        chat gemini-3.5-flash-lite
      document.index / topic tagging (Pydantic AI)    embeddings, tagger call
      INSERT INTO physical_deals ...

OpenTelemetry is the vendor-neutral standard, so the same spans go to Grafana (Tempo), Datadog,
Honeycomb or AWS X-Ray by changing one environment variable. Model and tool spans follow the
OpenTelemetry "gen_ai" naming, which those tools recognise.

Off unless an endpoint is set, with the standard variables:
    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318   (Grafana Alloy/Tempo, Datadog Agent, a collector)
    OTEL_SERVICE_NAME=tradechat-api                     (optional; defaults per process)
    OTEL_EXPORTER_OTLP_HEADERS=...                      (optional; API keys for hosted backends)

Every JSON log line written inside a span carries its trace_id and span_id, so a log line
links to its trace and back.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import Span, Status, StatusCode

from .settings import settings

log = logging.getLogger("tradechat.telemetry")
tracer = trace.get_tracer("tradechat")
_state: dict[str, TracerProvider] = {}  # the process's one tracer provider, once set up
SERVICE_VERSION = "1.0"
UNTRACED_URLS = "health,ready,review"  # load-balancer checks and static files
FLUSH_TIMEOUT_MS = 5000


def enabled() -> bool:
    """Return True once tracing has been set up in this process."""
    return "provider" in _state


def setup_tracing(service: str, exporter: SpanExporter | None = None) -> bool:
    """Start tracing if an OTLP endpoint is configured (or an exporter is given, in tests).

    Instruments the database, Redis, outgoing HTTP (the model providers) and Pydantic AI.
    Safe to call more than once; only the first call does anything.
    """
    if enabled():
        return True
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    if exporter is None and not endpoint:
        return False
    resource = Resource.create(
        {
            "service.name": os.environ.get("OTEL_SERVICE_NAME", service),
            "service.version": SERVICE_VERSION,
            "deployment.environment.name": settings().env,
        }
    )
    provider = TracerProvider(resource=resource)
    if exporter is None:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    else:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _state["provider"] = provider
    _instrument_libraries()
    log.info(
        "tracing on: service %s, exporting to %s", resource.attributes["service.name"], endpoint or "test exporter"
    )
    return True


def _instrument_libraries() -> None:
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.redis import RedisInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    from pydantic_ai import Agent

    # (the instrumentor classes are untyped upstream)
    SQLAlchemyInstrumentor().instrument()  # type: ignore[no-untyped-call]  # engines created from now on
    RedisInstrumentor().instrument()  # type: ignore[no-untyped-call]
    HTTPXClientInstrumentor().instrument()  # type: ignore[no-untyped-call]  # Gemini and other providers' HTTP calls
    Agent.instrument_all()  # Pydantic AI's own gen_ai spans for every model and tool call


def instrument_app(app: Any) -> None:
    """Trace every API request (except health checks and static files)."""
    if enabled():
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls=UNTRACED_URLS)


def flush() -> None:
    """Send buffered spans now. Lambda freezes the process after each invocation, so call this last."""
    if enabled():
        _state["provider"].force_flush(timeout_millis=FLUSH_TIMEOUT_MS)


def carrier() -> dict[str, str]:
    """Return the current trace context as text headers, to send with a queued job."""
    out: dict[str, str] = {}
    propagate.inject(out)
    return out


@contextmanager
def continued(headers: Mapping[str, str] | None) -> Iterator[None]:
    """Continue the trace a queued job came from, so the worker's spans join the request's trace."""
    token = otel_context.attach(propagate.extract(dict(headers or {})))
    try:
        yield
    finally:
        otel_context.detach(token)


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[Span]:
    """Run a block inside a span; an exception is recorded on it and marks it failed."""
    with tracer.start_as_current_span(name, attributes=_clean(attributes)) as s:
        yield s


def _clean(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Drop empty values; OpenTelemetry attributes must be str, bool, int, float or lists of them."""
    return {k: v for k, v in attributes.items() if v is not None}


def set_attributes(s: Span, **attributes: Any) -> None:
    """Add attributes to a span, skipping empty values."""
    s.set_attributes(_clean(attributes))


def mark_error(s: Span, error: BaseException) -> None:
    """Record an exception on a span and mark the span failed."""
    s.record_exception(error)
    s.set_status(Status(StatusCode.ERROR, str(error)[:200]))


def ids() -> tuple[str, str] | None:
    """Return the current trace and span ids as hex, for log lines; None outside a span."""
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return None
    return format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")

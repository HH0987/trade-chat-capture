"""Logging: JSON lines in prod (one object per line, CloudWatch-friendly), text locally.

Every line carries the request id (or job id) from a context variable, so a request can be
followed through the API, the queue and the worker, and, when tracing is on, the trace and span
ids, so each line links to its trace.
"""

from __future__ import annotations

import contextvars
import json
import logging
import time

from .settings import settings
from .telemetry import ids as current_ids

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per log line, carrying the request id, for CloudWatch queries."""

    def format(self, record: logging.LogRecord) -> str:
        """Render a log record as JSON."""
        out = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "request_id": getattr(record, "request_id", "-"),
            "msg": record.getMessage(),
        }
        if ids := current_ids():  # links the line to its trace in Grafana or Datadog
            out["trace_id"], out["span_id"] = ids
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out)


def setup_logging() -> None:
    """Configure logging once: JSON in production, readable text locally."""
    cfg = settings()
    handler = logging.StreamHandler()
    handler.addFilter(_ContextFilter())
    if cfg.env == "prod" or cfg.log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.WARNING)  # quiet third-party libraries
    logging.getLogger("tradechat").setLevel(cfg.log.upper())

"""SQS-triggered Lambda: runs queued jobs.

Reports partial batch failures, so only the failed messages are redelivered; after the queue's
maxReceiveCount they move to the dead-letter queue (alarmed in infra/template.yaml).
"""

from __future__ import annotations

import asyncio
import json
import logging
from functools import lru_cache
from typing import Any

from tradechat import telemetry
from tradechat.logs import request_id, setup_logging
from tradechat.settings import settings
from tradechat.store import TradeStore
from tradechat.worker import process_job

settings()
setup_logging()
telemetry.setup_tracing("tradechat-worker")
log = logging.getLogger("tradechat.worker")


@lru_cache(maxsize=1)
def get_store() -> TradeStore:
    """One connection pool per Lambda container, reused across invocations."""
    return TradeStore()


def handler(event: dict[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Run each queued job; return the SQS messages that failed so only those are retried."""
    store = get_store()
    failures = []
    for record in event.get("Records", []):
        body = json.loads(record["body"])
        job_id = body["job_id"]
        token = request_id.set(f"job:{job_id}")
        try:
            asyncio.run(process_job(job_id, store, body.get("trace")))
        except Exception:  # noqa: BLE001 - recorded on the job; let SQS redeliver this message
            log.exception("job %s failed; returning to queue", job_id)
            failures.append({"itemIdentifier": record["messageId"]})
        finally:
            request_id.reset(token)
    telemetry.flush()  # Lambda freezes the process after returning; send spans first
    return {"batchItemFailures": failures}

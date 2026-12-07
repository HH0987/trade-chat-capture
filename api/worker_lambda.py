"""SQS-triggered Lambda: runs queued jobs.

Reports partial batch failures, so only the failed messages are redelivered; after the queue's
maxReceiveCount they move to the dead-letter queue (alarmed in infra/template.yaml).
"""

from __future__ import annotations

import asyncio
import json
import logging

from tradechat.logs import request_id, setup_logging
from tradechat.settings import settings
from tradechat.store import TradeStore
from tradechat.worker import process_job

settings()
setup_logging()
log = logging.getLogger("tradechat.worker")
_store: TradeStore | None = None


def handler(event, context):
    global _store
    _store = _store or TradeStore()
    failures = []
    for record in event.get("Records", []):
        job_id = json.loads(record["body"])["job_id"]
        token = request_id.set(f"job:{job_id}")
        try:
            asyncio.run(process_job(job_id, _store))
        except Exception:  # noqa: BLE001 - recorded on the job; let SQS redeliver this message
            log.exception("job %s failed; returning to queue", job_id)
            failures.append({"itemIdentifier": record["messageId"]})
        finally:
            request_id.reset(token)
    return {"batchItemFailures": failures}

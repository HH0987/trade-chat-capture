"""Hand a job to whatever runs it: SQS in AWS, or the API process locally."""

from __future__ import annotations

import json
import logging
from functools import cache
from typing import TYPE_CHECKING, Any

from . import telemetry
from .settings import settings

if TYPE_CHECKING:
    from fastapi import BackgroundTasks

    from .store import TradeStore

log = logging.getLogger("tradechat.queue")


@cache
def _sqs() -> Any:  # boto3 clients are generated at runtime and untyped
    import boto3

    return boto3.client("sqs")


def enqueue(job_id: str, background_tasks: BackgroundTasks | None = None, store: TradeStore | None = None) -> str:
    """Queue a job: send it to SQS in AWS, or run it in the background of this process locally."""
    cfg = settings()
    if cfg.job_mode == "sqs":
        body = {"job_id": job_id, "trace": telemetry.carrier()}  # the worker continues this trace
        _sqs().send_message(QueueUrl=cfg.sqs_queue_url, MessageBody=json.dumps(body))
        log.info("job %s sent to SQS", job_id)
        return "sqs"
    from .worker import process_job_with_retries

    if background_tasks is None:
        raise RuntimeError("inline job mode needs a background task runner")
    background_tasks.add_task(process_job_with_retries, job_id, store, telemetry.carrier())
    return "inline"

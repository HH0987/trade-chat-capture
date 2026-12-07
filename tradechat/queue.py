"""Hand a job to whatever runs it: SQS in AWS, or the API process locally."""

from __future__ import annotations

import json
import logging
from functools import cache

from .settings import settings

log = logging.getLogger("tradechat.queue")


@cache
def _sqs():
    import boto3

    return boto3.client("sqs")


def enqueue(job_id: str, background_tasks=None, store=None) -> str:
    cfg = settings()
    if cfg.job_mode == "sqs":
        _sqs().send_message(QueueUrl=cfg.sqs_queue_url, MessageBody=json.dumps({"job_id": job_id}))
        log.info("job %s sent to SQS", job_id)
        return "sqs"
    from .worker import process_job_with_retries

    if background_tasks is None:
        raise RuntimeError("inline job mode needs a background task runner")
    background_tasks.add_task(process_job_with_retries, job_id, store)
    return "inline"

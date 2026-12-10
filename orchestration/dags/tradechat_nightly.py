"""Airflow DAG: the desk's nightly jobs, after the London close on weekdays.

    search index  ─┐
                   ├─> reconcile with exchange ─> daily report
    topic tags    ─┘

The work itself lives in tradechat/nightly.py (tested with the rest of the code); this file
only says when it runs, in what order, and how it retries. tradechat is imported inside each
task, not at the top, so the scheduler can parse this file quickly without loading the app.

Configuration comes from Airflow Variables (Admin > Variables), with defaults:
- tradechat_db_url: the database (default: TRADECHAT_DB_URL from the environment)
- tradechat_report_dir: where the Excel report is written (default: /opt/airflow/reports)
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pendulum
from airflow.sdk import Variable, dag, task

DEFAULT_REPORT_DIR = "/opt/airflow/reports"


def _db_url() -> str | None:
    return Variable.get("tradechat_db_url", default=None)


@dag(
    dag_id="tradechat_nightly",
    description="Re-index and re-tag conversations, reconcile the book, write the daily report",
    schedule="30 18 * * 1-5",  # 18:30 London, Monday to Friday
    start_date=pendulum.datetime(2026, 12, 1, tz="Europe/London"),
    catchup=False,  # yesterday's report is no use tomorrow; never backfill missed nights
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5), "retry_exponential_backoff": True},
    tags=["tradechat", "middle-office"],
)
def tradechat_nightly() -> None:
    """Run the nightly jobs in order."""

    @task(execution_timeout=timedelta(minutes=30))
    def search_index() -> dict[str, Any]:
        """Embed conversations not yet searchable."""
        from tradechat.nightly import index_missing

        return index_missing(_db_url())

    @task(execution_timeout=timedelta(minutes=60))
    def topic_tags() -> dict[str, Any]:
        """Tag threads not yet checked, so topic lists are complete."""
        from tradechat.nightly import tag_missing

        return tag_missing(_db_url())

    @task(execution_timeout=timedelta(minutes=10))
    def reconcile() -> dict[str, Any]:
        """Match the book against exchange confirms."""
        from tradechat.nightly import reconcile_book

        return reconcile_book(_db_url())

    @task(execution_timeout=timedelta(minutes=10))
    def daily_report(recon: dict[str, Any], **context: Any) -> dict[str, Any]:
        """Write the Excel report for the run's date (the logical date, so reruns rewrite the same file)."""
        from tradechat.nightly import write_report

        out = write_report(
            Variable.get("tradechat_report_dir", default=DEFAULT_REPORT_DIR), _db_url(), context["logical_date"].date()
        )
        return {**out, "breaks": recon["breaks"]}

    recon = reconcile()
    [search_index(), topic_tags()] >> recon
    daily_report(recon)


tradechat_nightly()

"""The nightly jobs, as plain functions; Airflow schedules them (orchestration/dags).

After the desk closes:
1. index_missing: embed any conversation that isn't searchable yet (an embedding call failed
   during the day, or the embedding model changed).
2. tag_missing: topic-tag any thread not yet checked, so "list every..." is complete again.
3. reconcile_book: match the day's book against exchange clearing confirms.
4. write_report: write the daily Excel report for middle office.

Each function takes a database URL and returns a small summary, which Airflow passes between
tasks and shows in its UI. Keeping the work here, not in the DAG file, means it's tested with
the rest of the code and can be run by hand without Airflow:

    python -m tradechat.nightly --out-dir reports/
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any

from .store import TradeStore


def _store(db_url: str | None) -> TradeStore:
    return TradeStore(db_url) if db_url else TradeStore()


def index_missing(db_url: str | None = None) -> dict[str, Any]:
    """Embed every chunk not yet embedded with the current model."""
    from .documents import DocumentStore

    return {"embedded_chunks": DocumentStore(_store(db_url)).index()}


def tag_missing(db_url: str | None = None, engine: str | None = None) -> dict[str, Any]:
    """Topic-tag every physical thread not yet checked; report coverage afterwards."""
    from .settings import settings
    from .tagging import TagStore, tag_documents

    store = _store(db_url)
    ts = TagStore(store)
    stats = tag_documents(store, ts.untagged(), engine or settings().tag_engine)
    return {**stats, "coverage": ts.coverage()}


def reconcile_book(db_url: str | None = None) -> dict[str, Any]:
    """Match the book against exchange confirms; return the counts."""
    from .book import reconcile

    r = reconcile(_store(db_url))
    return {"matched": r["matched"], "break_counts": r["break_counts"], "breaks": len(r["breaks"])}


def write_report(out_dir: str, db_url: str | None = None, as_of: date | None = None) -> dict[str, Any]:
    """Write the daily Excel report to out_dir/book_<date>.xlsx."""
    from .reports import daily_report

    as_of = as_of or date.today()
    path = Path(out_dir) / f"book_{as_of.isoformat()}.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(daily_report(_store(db_url), as_of))
    return {"report": str(path), "bytes": path.stat().st_size}


def main() -> None:
    """Run the nightly jobs in order, without Airflow."""
    ap = argparse.ArgumentParser(description="Run the nightly jobs once.")
    ap.add_argument("--out-dir", default="reports")
    ap.add_argument("--db", default=None)
    a = ap.parse_args()
    for step in (index_missing(a.db), tag_missing(a.db), reconcile_book(a.db), write_report(a.out_dir, a.db)):
        print(json.dumps(step))


if __name__ == "__main__":
    main()

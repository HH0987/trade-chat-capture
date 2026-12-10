"""The nightly jobs, without Airflow: each step works and reports what it did."""

import json
from datetime import date
from pathlib import Path

from tradechat import nightly
from tradechat.confirms import generate_confirms
from tradechat.documents import DocumentStore
from tradechat.physical.schema import Thread
from tradechat.pipeline import build_book
from tradechat.schema import TradeTicket
from tradechat.store import TradeStore

ROOT = Path(__file__).resolve().parent.parent


def test_nightly_steps(db_url, tmp_path):
    rows = [json.loads(line) for line in open(ROOT / "data" / "test_set.jsonl")]
    s = TradeStore(db_url)
    s.reset()
    build_book(s, rows, [TradeTicket.model_validate(r["truth"]) for r in rows], "truth")
    s.load_confirms(generate_confirms(rows)[0])
    for line in list(open(ROOT / "data" / "physical_test.jsonl"))[:10]:
        DocumentStore(s).save_thread(Thread.model_validate(json.loads(line)["thread"]))

    assert nightly.index_missing(db_url)["embedded_chunks"] > 0
    assert nightly.index_missing(db_url)["embedded_chunks"] == 0  # nothing left the second time
    tags = nightly.tag_missing(db_url, "keywords")
    assert tags["tagged"] == 10 and tags["coverage"]["complete"]
    recon = nightly.reconcile_book(db_url)
    assert recon["matched"] > 0 and recon["breaks"] == sum(recon["break_counts"].values())
    out = nightly.write_report(str(tmp_path / "r"), db_url, date(2026, 12, 10))
    assert Path(out["report"]).name == "book_2026-12-10.xlsx" and out["bytes"] > 0

import json
from pathlib import Path

import pytest

from eval.book_questions import close, make_questions, sql_answer, tool_answer
from tradechat.book import positions, reconcile
from tradechat.confirms import generate_confirms
from tradechat.pipeline import build_book, score_recon
from tradechat.schema import Product, Side, Status, Structure, TradeTicket
from tradechat.store import ConflictError, SegregationError, TradeStore

ROOT = Path(__file__).resolve().parent.parent
ROWS = [json.loads(l) for l in open(ROOT / "data" / "test_set.jsonl")]


def t(**kw):
    base = dict(status=Status.DONE, side=Side.BUY, product=Product.BRENT, structure=Structure.SPREAD,
                tenor="MAR27/APR27", volume_lots=10.0, price=0.38, counterparty_trader="s.okafor",
                counterparty="NGET")
    return TradeTicket(**{**base, **kw})


def test_lifecycle_and_history(db_url):
    s = TradeStore(db_url)
    s.reset()
    tid = s.record_capture("c1", "2026-12-04", "jfox", t(), [], "agent")
    assert s.trades()[0]["state"] == "inferred"
    s.confirm(tid, "harry")
    # A later read of the same chat changes the size: back to inferred, needs confirming again.
    s.record_capture("c1", "2026-12-04", "jfox", t(volume_lots=15.0), [], "agent")
    row = s.trades()[0]
    assert (row["state"], row["version"], row["volume_lots"]) == ("inferred", 3, 15.0)
    s.record_capture("c1", "2026-12-04", "jfox", TradeTicket(status=Status.CANCELLED), [], "agent")
    assert s.trades() == []
    with pytest.raises(ValueError):
        s.confirm(tid, "harry")
    kinds = [e["event_type"] for e in s.history(tid)]
    assert kinds == ["CAPTURED", "CONFIRMED", "AMENDED", "CANCELLED"]
    assert s.record_capture("c2", "2026-12-04", "jfox", TradeTicket(status=Status.DISCUSSED), [], "agent") is None


def test_controls_locking_segregation_read_only(db_url):
    s = TradeStore(db_url)
    s.reset()
    tid = s.record_capture("c1", "2026-12-04", "jfox", t(), [], "agent")
    with pytest.raises(SegregationError):
        s.confirm(tid, "jfox", 1)                      # can't approve your own trade
    s.record_capture("c1", "2026-12-04", "jfox", t(volume_lots=20.0), [], "agent")  # now version 2
    with pytest.raises(ConflictError):
        s.confirm(tid, "harry", 1)                     # reviewed version 1, it has since changed
    assert s.confirm(tid, "harry", 2) == 3

    ro = TradeStore(db_url, read_only=True)
    assert len(ro.trades()) == 1                       # reads work
    with pytest.raises(Exception):
        ro.reject(tid, "harry", "no", 3)               # the database refuses the write
    assert s.trades()[0]["state"] == "confirmed"


def test_spread_positions_split_into_legs(db_url):
    s = TradeStore(db_url)
    s.reset()
    s.record_capture("c1", "2026-12-04", "jfox", t(), [], "agent")
    s.record_capture("c2", "2026-12-04", "jfox", t(structure=Structure.OUTRIGHT, tenor="APR27", side=Side.SELL,
                                          volume_lots=4.0, price=71.2), [], "agent")
    got = {(r["tenor"]): r["net_lots"] for r in positions(s, "BRENT")}
    assert got == {"MAR27": 10.0, "APR27": -14.0}


def test_reconciliation_finds_exactly_the_injected_breaks(db_url):
    s = TradeStore(db_url)
    truth = [TradeTicket.model_validate(r["truth"]) for r in ROWS]
    build_book(s, ROWS, truth, "truth")
    confirms, injected = generate_confirms(ROWS)
    s.load_confirms(confirms)
    sc = score_recon(ROWS, truth, reconcile(s), injected)
    assert sc["injected_breaks_found"] == sc["injected_breaks"] > 0
    assert sc["other_breaks"] == 0 and sc["tickets_wrong"] == 0


def test_book_tools_match_independent_sql(db_url):
    s = TradeStore(db_url)
    build_book(s, ROWS, [TradeTicket.model_validate(r["truth"]) for r in ROWS], "truth")
    for q in make_questions(s, 50):
        assert close(tool_answer(s, q), sql_answer(s, q), q["tol"]), q["question"]

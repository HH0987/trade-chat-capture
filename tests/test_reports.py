"""The daily report: pandas P&L agrees with the book's own figure, and every sheet is there."""

import io
import json
from datetime import date
from pathlib import Path

import pandas as pd

from tradechat import book
from tradechat.confirms import generate_confirms
from tradechat.pipeline import build_book
from tradechat.reports import daily_report, positions_grid, trade_pnl
from tradechat.schema import TradeTicket
from tradechat.store import TradeStore

ROOT = Path(__file__).resolve().parent.parent
ROWS = [json.loads(line) for line in open(ROOT / "data" / "test_set.jsonl")]


def booked(db_url):
    s = TradeStore(db_url)
    s.reset()
    build_book(s, ROWS, [TradeTicket.model_validate(r["truth"]) for r in ROWS], "truth")
    s.load_confirms(generate_confirms(ROWS)[0])
    return s


def test_pandas_pnl_matches_the_book_to_the_cent(db_url):
    s = booked(db_url)
    pnl = trade_pnl(s)
    by_ccy = pnl.groupby("currency")["pnl"].sum().round(2).to_dict()
    assert by_ccy == book.mark_to_market(s)["mtm_by_currency"]
    assert len(pnl) == book.mark_to_market(s)["trades"]
    grid = positions_grid(s)
    assert grid.loc["BRENT"].sum() == sum(p["net_lots"] for p in book.positions(s) if p["product"] == "BRENT")


def test_workbook_has_every_sheet(db_url):
    s = booked(db_url)
    sheets = pd.read_excel(io.BytesIO(daily_report(s, date(2026, 12, 10))), sheet_name=None)
    assert list(sheets) == ["Summary", "Positions", "Trade P&L", "Breaks", "Review queue"]
    summary = dict(zip(sheets["Summary"]["item"], sheets["Summary"]["value"], strict=True))
    assert summary["Report date"] == "2026-12-10"
    recon = book.reconcile(s)
    assert len(sheets["Breaks"]) == len(recon["breaks"])
    assert summary["Matched with exchange confirms"] == recon["matched"]


def test_empty_book_still_makes_a_report(db_url):
    s = TradeStore(db_url)
    s.reset()
    sheets = pd.read_excel(io.BytesIO(daily_report(s)), sheet_name=None)
    assert len(sheets) == 5

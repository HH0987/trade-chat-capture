"""The daily book report for middle office, built with pandas and written to Excel.

One workbook, five sheets:
- Summary: the book in numbers (trades by state, P&L by currency, reconciliation breaks,
  physical deals by status).
- Positions: net lots by product and delivery month, as a product x month grid (a pandas
  pivot table), so the shape of the book is visible at a glance.
- Trade P&L: every live trade marked against today's curve, largest moves first.
- Breaks: everything the reconciliation against exchange confirms couldn't match.
- Review queue: futures trades and physical deals waiting for review, with their flags in
  plain English.

The P&L here is worked out with pandas, column by column, separately from
``book.mark_to_market``; a test checks that the two agree to the cent.

    python -m tradechat.reports --out book_2026-12-10.xlsx
"""

from __future__ import annotations

import argparse
import io
from datetime import date
from typing import Any

import pandas as pd

from . import book
from .flag_text import explain
from .physical.store import PhysicalStore
from .refdata import CONTRACT_SPECS, curve_price
from .store import TradeStore

SHEET_COL_WIDTH = 18
MAX_COL_WIDTH = 60


def _flag_text(flags: list[Any] | None) -> str:
    names = [f if isinstance(f, str) else f["flag"] for f in flags or []]
    return "; ".join(explain(n) for n in names)


def trade_pnl(store: TradeStore) -> pd.DataFrame:
    """Every live trade marked against today's curve, with its P&L in the product's currency."""
    trades = pd.DataFrame(store.trades(book.LIVE))
    cols = ["trade_id", "state", "side", "product", "tenor", "volume_lots", "price", "counterparty", "our_trader"]
    if trades.empty:
        return pd.DataFrame(columns=[*cols, "lot_size", "currency", "curve_mid", "pnl"])
    trades = trades[cols].copy()
    specs = pd.DataFrame(
        [
            {"product": p, "lot_size": s["lot_size"], "currency": s["unit"].split("/")[0]}
            for p, s in CONTRACT_SPECS.items()
        ]
    )
    trades = trades.merge(specs, on="product", how="left")
    trades["curve_mid"] = [curve_price(p, t) for p, t in zip(trades["product"], trades["tenor"], strict=True)]
    sign = trades["side"].map({"buy": 1, "sell": -1})
    trades["pnl"] = (sign * trades["volume_lots"] * trades["lot_size"] * (trades["curve_mid"] - trades["price"])).round(
        2
    )
    return trades.sort_values("pnl", key=lambda s: s.abs(), ascending=False, ignore_index=True)


def positions_grid(store: TradeStore) -> pd.DataFrame:
    """Net lots as a product x delivery-month grid (spreads already split into their two legs)."""
    pos = pd.DataFrame(book.positions(store))
    if pos.empty:
        return pd.DataFrame()
    grid = pos.pivot_table(index="product", columns="tenor", values="net_lots", aggfunc="sum", fill_value=0)
    months = sorted(grid.columns, key=lambda t: (t[3:], "JANFEBMARAPRMAYJUNJULAUGSEPOCTNOVDEC".index(t[:3])))
    return grid[months]


def review_queue(store: TradeStore) -> pd.DataFrame:
    """Futures trades and physical deals waiting for review, with their flags explained."""
    futures = pd.DataFrame(store.trades(("inferred",)))
    rows: list[pd.DataFrame] = []
    if not futures.empty:
        rows.append(
            pd.DataFrame(
                {
                    "kind": "futures",
                    "id": futures["trade_id"],
                    "what": futures["side"].fillna("?")
                    + " "
                    + futures["volume_lots"].astype("string").fillna("?")
                    + " lots "
                    + futures["product"].fillna("?")
                    + " "
                    + futures["tenor"].fillna(""),
                    "counterparty": futures["counterparty"],
                    "our_trader": futures["our_trader"],
                    "flags": futures["flags"].map(_flag_text),
                }
            )
        )
    deals = pd.DataFrame(PhysicalStore(store).deals("inferred"))
    if not deals.empty:
        terms = pd.json_normalize(deals["terms"].tolist())
        rows.append(
            pd.DataFrame(
                {
                    "kind": "physical",
                    "id": deals["deal_id"],
                    "what": terms.get("side", pd.Series(dtype="string")).fillna("?")
                    + " "
                    + deals["grade"].fillna("?")
                    + " "
                    + terms.get("incoterm", pd.Series(dtype="string")).fillna(""),
                    "counterparty": deals["counterparty"],
                    "our_trader": deals["our_trader"],
                    "flags": deals["flags"].map(_flag_text),
                }
            )
        )
    if not rows:
        return pd.DataFrame(columns=["kind", "id", "what", "counterparty", "our_trader", "flags"])
    return pd.concat(rows, ignore_index=True)


def breaks_frame(recon: dict[str, Any]) -> pd.DataFrame:
    """Reconciliation breaks flattened to one row each."""
    if not recon["breaks"]:
        return pd.DataFrame(columns=["type", "trade_id", "confirm_id"])
    return pd.json_normalize(recon["breaks"], sep=" ")


def summary(store: TradeStore, pnl: pd.DataFrame, recon: dict[str, Any], as_of: date) -> pd.DataFrame:
    """Collect the headline numbers, one per row."""
    by_state = pnl["state"].value_counts() if not pnl.empty else pd.Series(dtype=int)
    by_ccy = pnl.groupby("currency")["pnl"].sum().round(2) if not pnl.empty else pd.Series(dtype=float)
    deals = pd.DataFrame(PhysicalStore(store).deals())
    deal_counts = deals["state"].value_counts() if not deals.empty else pd.Series(dtype=int)
    items: list[tuple[str, Any]] = [
        ("Report date", as_of.isoformat()),
        ("Live futures trades", len(pnl)),
        ("...waiting for review", int(by_state.get("inferred", 0))),
        ("...confirmed", int(by_state.get("confirmed", 0))),
        *[(f"P&L against today's curve ({ccy})", float(v)) for ccy, v in by_ccy.items()],
        ("Matched with exchange confirms", recon["matched"]),
        *[(f"Breaks: {k}", v) for k, v in sorted(recon["break_counts"].items())],
        *[(f"Physical deals: {k}", int(v)) for k, v in deal_counts.items()],
    ]
    return pd.DataFrame(items, columns=["item", "value"])


def daily_report(store: TradeStore, as_of: date | None = None) -> bytes:
    """Build the workbook and return it as .xlsx bytes."""
    as_of = as_of or date.today()
    pnl = trade_pnl(store)
    recon = book.reconcile(store)
    sheets: dict[str, tuple[pd.DataFrame, bool]] = {  # sheet -> (frame, keep the index)
        "Summary": (summary(store, pnl, recon, as_of), False),
        "Positions": (positions_grid(store), True),
        "Trade P&L": (pnl, False),
        "Breaks": (breaks_frame(recon), False),
        "Review queue": (review_queue(store), False),
    }
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xl:
        for name, (frame, index) in sheets.items():
            frame.to_excel(xl, sheet_name=name, index=index)
            ws = xl.sheets[name]
            ws.freeze_panes = "B2" if index else "A2"
            for col in ws.columns:
                longest = max((len(str(c.value)) for c in col if c.value is not None), default=0)
                ws.column_dimensions[col[0].column_letter].width = min(max(SHEET_COL_WIDTH, longest + 2), MAX_COL_WIDTH)
    return buf.getvalue()


def main() -> None:
    """Write today's report to a file."""
    ap = argparse.ArgumentParser(description="Write the daily book report to Excel.")
    ap.add_argument("--out", required=True)
    ap.add_argument("--db", default=None)
    a = ap.parse_args()
    store = TradeStore(a.db) if a.db else TradeStore()
    with open(a.out, "wb") as fh:
        fh.write(daily_report(store))
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()

"""Questions a desk asks of its book: positions, trades, mark-to-market, curve risk, breaks.

These functions back the MCP "desk-book" tools. They are fixed, parameterised queries: the
agent chooses which to call and with what filters, but never writes SQL. The question
eval checks every one of them against answers computed separately in raw SQL.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import polars as pl

from . import telemetry
from .refdata import CONTRACT_SPECS, COUNTERPARTIES, curve_price
from .store import TradeStore

PRICE_EPSILON = 1e-9  # book and exchange values closer than this are treated as equal

LIVE = ("inferred", "confirmed")


def _states(include_unconfirmed: bool) -> tuple[str, ...]:
    return LIVE if include_unconfirmed else ("confirmed",)


def _sign(side: str) -> int:
    return 1 if side == "buy" else -1


def _legs(t: dict[str, Any]) -> list[tuple[str, int]]:
    """Split a trade into signed legs: buying MAR27/APR27 is long MAR27, short APR27."""
    s = _sign(t["side"]) * t["volume_lots"]
    if t["structure"] == "spread":
        a, b = t["tenor"].split("/")
        return [(a, s), (b, -s)]
    return [(t["tenor"], s)]


def _filter(
    rows: list[dict[str, Any]],
    product: str | None = None,
    counterparty: str | None = None,
    side: str | None = None,
    tenor: str | None = None,
) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if product and r["product"] != product.upper():
            continue
        if counterparty and r["counterparty"] != counterparty.upper():
            continue
        if side and r["side"] != side.lower():
            continue
        if tenor and tenor.upper() not in (r["tenor"] or "").split("/"):
            continue
        out.append(r)
    return out


def positions(
    store: TradeStore,
    product: str | None = None,
    tenor: str | None = None,
    counterparty: str | None = None,
    include_unconfirmed: bool = True,
) -> list[dict[str, Any]]:
    """Net lots by product and month, with spreads split into their legs."""
    rows = _filter(store.trades(_states(include_unconfirmed)), product, counterparty)
    net: dict[tuple[Any, ...], float] = defaultdict(float)
    for r in rows:
        for t, leg_lots in _legs(r):
            net[(r["product"], t)] += leg_lots
    out = []
    for (p, t), lots in sorted(net.items()):
        if tenor and t != tenor.upper():
            continue
        spec = CONTRACT_SPECS[p]
        out.append(
            {
                "product": p,
                "tenor": t,
                "net_lots": lots,
                "net_quantity": lots * spec["lot_size"],
                "quantity_unit": spec["lot_unit"],
            }
        )
    return out


def list_trades(
    store: TradeStore,
    product: str | None = None,
    tenor: str | None = None,
    counterparty: str | None = None,
    side: str | None = None,
    state: str | None = None,
) -> list[dict[str, Any]]:
    """Live trades, filtered by any of product, tenor, counterparty, side or state."""
    states = (state,) if state else LIVE
    rows = _filter(store.trades(states), product, counterparty, side, tenor)
    keep = (
        "trade_id",
        "chat_id",
        "our_trader",
        "counterparty_trader",
        "version",
        "state",
        "side",
        "product",
        "structure",
        "tenor",
        "volume_lots",
        "price",
        "counterparty",
        "flags",
    )
    return [{k: r[k] for k in keep} for r in rows]


def mark_to_market(
    store: TradeStore,
    product: str | None = None,
    counterparty: str | None = None,
    include_unconfirmed: bool = True,
) -> dict[str, Any]:
    """P&L of live trades against today's curve, by currency (products are priced in USD or EUR)."""
    rows = _filter(store.trades(_states(include_unconfirmed)), product, counterparty)
    by_ccy: dict[str, float] = defaultdict(float)
    for r in rows:
        spec = CONTRACT_SPECS[r["product"]]
        mid = curve_price(r["product"], r["tenor"])
        pnl = _sign(r["side"]) * r["volume_lots"] * spec["lot_size"] * (mid - r["price"])
        by_ccy[spec["unit"].split("/")[0]] += pnl
    return {"trades": len(rows), "mtm_by_currency": {k: round(v, 2) for k, v in by_ccy.items()}}


def curve_shift_pnl(store: TradeStore, product: str, shift: float, include_unconfirmed: bool = True) -> dict[str, Any]:
    """P&L change if the whole curve for a product moves by `shift` (in its price unit).

    Spreads have no exposure to a parallel move: the legs cancel.
    """
    p = product.upper()
    spec = CONTRACT_SPECS[p]
    net_lots = sum(x["net_lots"] for x in positions(store, product=p, include_unconfirmed=include_unconfirmed))
    return {
        "product": p,
        "shift": shift,
        "price_unit": spec["unit"],
        "pnl_change": round(net_lots * spec["lot_size"] * shift, 2),
        "currency": spec["unit"].split("/")[0],
    }


def list_counterparties() -> list[dict[str, Any]]:
    """Every counterparty with its code, name and status."""
    return [{"code": c, **v} for c, v in COUNTERPARTIES.items()]


# ---------- reconciliation against exchange clearing confirms ----------

MATCH_FIELDS = ("side", "product", "tenor", "volume_lots", "price")


KEY = ("side", "product", "tenor", "_vol", "_price")  # match key; numbers rounded to 6 dp
PAIR_KEY = ("side", "product", "tenor")
ROUND_DP = 6


def _frame(rows: list[dict[str, Any]], id_col: str) -> pl.DataFrame:
    """Put the matching columns of book or exchange rows in a Polars frame, in their original order."""
    schema = {
        id_col: pl.String,
        "side": pl.String,
        "product": pl.String,
        "tenor": pl.String,
        "volume_lots": pl.Float64,
        "price": pl.Float64,
    }
    df = pl.DataFrame([{k: r[k] for k in schema} for r in rows], schema=schema, orient="row")
    return df.with_row_index("_row").with_columns(
        pl.col("volume_lots").round(ROUND_DP).alias("_vol"),
        pl.col("price").round(ROUND_DP).alias("_price"),
    )


def reconcile(store: TradeStore) -> dict[str, Any]:
    """Match live trades in the book to clearing confirms, with Polars doing the matching.

    1. Exact match on side, product, tenor, volume and price: a join. Where several trades
       share the same terms, each is paired with a different confirm (numbered within the key).
    2. What's left is paired on side, product and tenor with the nearest confirm by volume, then
       price, and reported as a break with the fields that differ. Candidates come from a join;
       the pairing goes one trade at a time, in book order, so no confirm is used twice.
    3. Anything still unpaired is "in book, not at exchange" or "at exchange, not in book"
       (anti-joins). Rejected and cancelled trades are not expected at the exchange.
    """
    with telemetry.span("reconcile") as s:
        result = _reconcile(store)
        telemetry.set_attributes(
            s, **{"tradechat.recon.matched": result["matched"], "tradechat.recon.breaks": len(result["breaks"])}
        )
        return result


def _reconcile(store: TradeStore) -> dict[str, Any]:
    book_rows = store.trades(LIVE)
    conf_rows = store.confirms()
    by_trade = {b["trade_id"]: b for b in book_rows}
    by_confirm = {c["confirm_id"]: c for c in conf_rows}
    book = _frame(book_rows, "trade_id")
    conf = _frame(conf_rows, "confirm_id")

    # 1. exact matches, one-to-one within each key
    numbered = pl.int_range(pl.len()).over(KEY).alias("_n")
    complete = book.drop_nulls(["side", "_vol", "_price"]).with_columns(numbered)
    matched = complete.join(conf.with_columns(numbered), on=[*KEY, "_n"], how="inner").select("trade_id", "confirm_id")
    rest_b = book.join(matched, on="trade_id", how="anti").sort("_row")
    rest_c = conf.join(matched, on="confirm_id", how="anti").sort("_row")

    # 2. nearest remaining confirm for each remaining trade
    candidates = (
        rest_b.join(rest_c, on=list(PAIR_KEY), how="inner", suffix="_c")
        .with_columns(
            (pl.col("volume_lots_c") - pl.col("volume_lots").fill_null(0)).abs().alias("_dv"),
            (pl.col("price_c") - pl.col("price").fill_null(0)).abs().alias("_dp"),
        )
        .sort("_row", "_dv", "_dp", "_row_c")
    )
    paired: dict[str, str] = {}
    used: set[str] = set()
    for trade_id, confirm_id in candidates.select("trade_id", "confirm_id").iter_rows():
        if trade_id not in paired and confirm_id not in used:
            paired[trade_id] = confirm_id
            used.add(confirm_id)

    breaks: list[dict[str, Any]] = []
    for trade_id in rest_b["trade_id"]:
        b = by_trade[trade_id]
        if trade_id in paired:
            c = by_confirm[paired[trade_id]]
            diff = {
                f: {"book": b[f], "exchange": c[f]}
                for f in ("volume_lots", "price")
                if b[f] is None or abs(b[f] - c[f]) > PRICE_EPSILON
            }
            breaks.append({"type": "MISMATCH", "trade_id": trade_id, "confirm_id": c["confirm_id"], "diff": diff})
        else:
            breaks.append({"type": "NOT_AT_EXCHANGE", "trade_id": trade_id})
    # 3. confirms nobody claimed
    for confirm_id in rest_c.filter(~pl.col("confirm_id").is_in(list(used)))["confirm_id"]:
        c = by_confirm[confirm_id]
        breaks.append({"type": "NOT_IN_BOOK", "confirm_id": confirm_id, "detail": {f: c[f] for f in MATCH_FIELDS}})

    counts = pl.DataFrame({"type": [b["type"] for b in breaks]}, schema={"type": pl.String})
    by_type = counts.group_by("type").len().sort("type")
    return {
        "matched": matched.height,
        "breaks": breaks,
        "break_counts": dict(by_type.iter_rows()),
    }

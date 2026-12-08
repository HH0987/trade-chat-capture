"""Questions a desk asks of its book: positions, trades, mark-to-market, curve risk, breaks.

These functions back the MCP "desk-book" tools. They are fixed, parameterised queries: the
agent chooses which to call and with what filters, but never writes SQL. The question
eval checks every one of them against answers computed separately in raw SQL.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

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


def reconcile(store: TradeStore) -> dict[str, Any]:
    """Match live trades in the book to clearing confirms.

    1. Exact match on side, product, tenor, volume and price.
    2. What's left is paired on side, product and tenor, and reported as a break with the
       fields that differ.
    3. Anything still unpaired is "in book, not at exchange" or "at exchange, not in book".
    Rejected and cancelled trades are not expected at the exchange.
    """
    book = store.trades(LIVE)
    conf = store.confirms()
    used_b, used_c = set(), set()

    def key(r: dict[str, Any], fields: tuple[str, ...]) -> tuple[Any, ...]:
        return tuple(round(r[f], 6) if isinstance(r[f], float) else r[f] for f in fields)

    index: defaultdict[tuple[Any, ...], list[str]] = defaultdict(list)
    for c in conf:
        index[key(c, MATCH_FIELDS)].append(c["confirm_id"])
    matched = []
    for b in book:
        if b["price"] is None or b["volume_lots"] is None or b["side"] is None:
            continue
        ids = index.get(key(b, MATCH_FIELDS))
        while ids:
            cid = ids.pop()
            if cid not in used_c:
                used_b.add(b["trade_id"])
                used_c.add(cid)
                matched.append((b["trade_id"], cid))
                break

    rest_c = {c["confirm_id"]: c for c in conf if c["confirm_id"] not in used_c}
    breaks = []
    for b in book:
        if b["trade_id"] in used_b:
            continue
        cands = [
            c for c in rest_c.values() if key(c, ("side", "product", "tenor")) == key(b, ("side", "product", "tenor"))
        ]
        if cands:
            c = min(
                cands,
                key=lambda c: (abs(c["volume_lots"] - (b["volume_lots"] or 0)), abs(c["price"] - (b["price"] or 0))),
            )
            diff = {
                f: {"book": b[f], "exchange": c[f]}
                for f in ("volume_lots", "price")
                if b[f] is None or abs(b[f] - c[f]) > PRICE_EPSILON
            }
            breaks.append({"type": "MISMATCH", "trade_id": b["trade_id"], "confirm_id": c["confirm_id"], "diff": diff})
            del rest_c[c["confirm_id"]]
        else:
            breaks.append({"type": "NOT_AT_EXCHANGE", "trade_id": b["trade_id"]})
    for c in rest_c.values():
        breaks.append({"type": "NOT_IN_BOOK", "confirm_id": c["confirm_id"], "detail": {f: c[f] for f in MATCH_FIELDS}})
    counts: defaultdict[str, int] = defaultdict(int)
    for b in breaks:
        counts[b["type"]] += 1
    return {"matched": len(matched), "breaks": breaks, "break_counts": dict(counts)}

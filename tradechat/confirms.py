"""Synthetic exchange clearing confirms for the test set's real trades, with known breaks.

Breaks are injected at fixed rates so the reconciliation can be scored: when the book is
built from the true tickets, reconcile() should find exactly the injected breaks and nothing
else. When the book comes from an extractor, every extra break points at an extraction error.
"""

from __future__ import annotations

import random

from .refdata import CONTRACT_SPECS, TENORS, TRADE_DATE, curve_price
from .schema import Status, TradeTicket

# Synthetic clearing feed: a random draw below each cut-off gives that kind of break
# (4% missing at the exchange, 6% price one tick off, 5% wrong lots; the rest match).
MISSING_BELOW = 0.04
PRICE_BREAK_BELOW = 0.10
VOLUME_BREAK_BELOW = 0.15


def generate_confirms(rows: list[dict], seed: int = 11) -> tuple[list[dict], list[dict]]:
    """Make a synthetic exchange clearing feed from the truth, with known breaks injected for scoring."""
    rng = random.Random(seed)
    confirms, injected = [], []
    for row in rows:
        t = TradeTicket.model_validate(row["truth"])
        if t.status != Status.DONE:
            continue
        cid = f"X-{row['chat']['chat_id']}"
        tid = f"T-{row['chat']['chat_id']}"
        c = {
            "confirm_id": cid,
            "trade_date": TRADE_DATE,
            "side": t.side.value,
            "product": t.product.value,
            "tenor": t.tenor,
            "volume_lots": t.volume_lots,
            "price": t.price,
        }
        x = rng.random()
        if x < MISSING_BELOW:
            injected.append({"type": "NOT_AT_EXCHANGE", "trade_id": tid})
            continue
        if x < PRICE_BREAK_BELOW:
            tick = CONTRACT_SPECS[t.product.value]["tick"]
            c["price"] = round(t.price + rng.choice([-1, 1]) * tick, 6)
            injected.append({"type": "MISMATCH", "trade_id": tid, "confirm_id": cid, "field": "price"})
        elif x < VOLUME_BREAK_BELOW:
            c["volume_lots"] = t.volume_lots + rng.choice([-5, 5, 10])
            if c["volume_lots"] <= 0:
                c["volume_lots"] = t.volume_lots + 5
            injected.append({"type": "MISMATCH", "trade_id": tid, "confirm_id": cid, "field": "volume_lots"})
        confirms.append(c)

    # Trades the exchange has that no chat explains (e.g. done on the phone, never booked).
    # Keep them clear of real trades' side/product/tenor so each is unambiguously an orphan.
    taken = {(c["side"], c["product"], c["tenor"]) for c in confirms} | {
        (r["truth"]["side"], r["truth"]["product"], r["truth"]["tenor"]) for r in rows if r["truth"]["status"] == "done"
    }
    for i in range(3):
        while True:
            p, tenor, side = rng.choice(list(CONTRACT_SPECS)), rng.choice(TENORS), rng.choice(["buy", "sell"])
            if (side, p, tenor) not in taken:
                taken.add((side, p, tenor))
                break
        cid = f"X-orphan-{i}"
        confirms.append(
            {
                "confirm_id": cid,
                "trade_date": TRADE_DATE,
                "side": side,
                "product": p,
                "tenor": tenor,
                "volume_lots": float(rng.choice([5, 10, 20])),
                "price": curve_price(p, tenor),
            }
        )
        injected.append({"type": "NOT_IN_BOOK", "confirm_id": cid})
    return confirms, injected

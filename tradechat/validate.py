"""Deterministic checks on an extracted ticket. The LLM extracts; this code decides what to flag.

Flags are for a human to look at before the ticket is booked, not automatic rejections.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from .refdata import CONTRACT_SPECS, COUNTERPARTIES, TRADER_DIRECTORY, curve_price
from .schema import Status, TradeTicket

TICK_EPSILON = 1e-6  # allows for floating-point error when checking a price is a whole number of ticks


class Flag(str, Enum):
    """Reasons a futures ticket needs a person to look at it."""

    MISSING_FIELD = "MISSING_FIELD"
    INVALID_TENOR = "INVALID_TENOR"
    OFF_TICK = "OFF_TICK"
    OFF_MARKET = "OFF_MARKET"
    UNKNOWN_COUNTERPARTY = "UNKNOWN_COUNTERPARTY"
    COUNTERPARTY_SUSPENDED = "COUNTERPARTY_SUSPENDED"


def enrich(ticket: TradeTicket) -> TradeTicket:
    """Resolve the counterparty code from the chat handle in code, whatever the extractor said."""
    if ticket.status != Status.DONE or ticket.counterparty_trader is None:
        return ticket
    return ticket.model_copy(update={"counterparty": TRADER_DIRECTORY.get(ticket.counterparty_trader)})


REQUIRED = ["side", "product", "structure", "tenor", "volume_lots", "price", "counterparty_trader"]


def validate(ticket: TradeTicket) -> list[dict[str, Any]]:
    """Return a list of {flag, detail}. Only DONE tickets are checked."""
    if ticket.status != Status.DONE:
        return []
    out: list[dict[str, Any]] = []

    missing = [f for f in REQUIRED if getattr(ticket, f) is None]
    if missing:
        out.append({"flag": Flag.MISSING_FIELD.value, "detail": f"missing: {', '.join(missing)}"})

    # Counterparty: resolve from the handle ourselves rather than trusting the model's code.
    if ticket.counterparty_trader is not None:
        code = TRADER_DIRECTORY.get(ticket.counterparty_trader)
        if code is None:
            out.append(
                {
                    "flag": Flag.UNKNOWN_COUNTERPARTY.value,
                    "detail": f"handle {ticket.counterparty_trader!r} not in trader directory",
                }
            )
        elif COUNTERPARTIES[code]["status"] != "active":
            out.append(
                {
                    "flag": Flag.COUNTERPARTY_SUSPENDED.value,
                    "detail": f"{code} status is {COUNTERPARTIES[code]['status']}",
                }
            )

    if ticket.product is None or ticket.tenor is None:
        return out
    product = ticket.product.value
    spec = CONTRACT_SPECS[product]
    mid = curve_price(product, ticket.tenor)
    if mid is None:
        out.append({"flag": Flag.INVALID_TENOR.value, "detail": f"{ticket.tenor} not on {product} curve"})
        return out

    if ticket.price is not None:
        ticks = ticket.price / spec["tick"]
        if abs(ticks - round(ticks)) > TICK_EPSILON:
            out.append(
                {"flag": Flag.OFF_TICK.value, "detail": f"{ticket.price} is not a multiple of tick {spec['tick']}"}
            )
        if abs(ticket.price - mid) > spec["off_market_abs"]:
            out.append(
                {
                    "flag": Flag.OFF_MARKET.value,
                    "detail": f"price {ticket.price} vs curve {mid} (limit ±{spec['off_market_abs']})",
                }
            )
    return out

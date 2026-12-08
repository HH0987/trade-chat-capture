"""Synthetic reference data: forward curves, contract specs and counterparties.

All names and prices are invented. Curves are as of TRADE_DATE and are only used to
sense-check extracted prices, so they need to be plausible, not real.
"""

from __future__ import annotations

from typing import Any

from .refdata_loader import counterparties as _cp
from .refdata_loader import futures as _fut

TRADE_DATE = "2026-12-04"  # as-of date of the synthetic curves and test chats

MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
# Exchange month codes, used by traders as shorthand (e.g. H7 = MAR27).
MONTH_CODES = dict(zip("FGHJKMNQUVXZ", MONTHS))
TENORS = [f"{m}27" for m in MONTHS]  # curve runs JAN27 to DEC27

# Loaded from tradechat/refdata_files (or TRADECHAT_REFDATA_DIR) and validated at import.
CONTRACT_SPECS: dict[str, dict[str, Any]] = {k: v.model_dump() for k, v in _fut().contracts.items()}
PRODUCT_ALIASES: dict[str, list[str]] = _fut().product_aliases


def _round_tick(x: float, tick: float) -> float:
    return round(round(x / tick) * tick, 6)


def _build_curves() -> dict[str, dict[str, float]]:
    curves = {}
    for prod, s in CONTRACT_SPECS.items():
        curves[prod] = {
            t: _round_tick(s["front_price"] + i * s["monthly_roll"], s["tick"]) for i, t in enumerate(TENORS)
        }
    # Winter premium for gas: kink the curve so spreads are not all identical.
    for prod in ("TTF", "HH"):
        for t in ("JAN27", "FEB27", "DEC27"):
            curves[prod][t] = _round_tick(curves[prod][t] * 1.06, CONTRACT_SPECS[prod]["tick"])
    return curves


FORWARD_CURVES = _build_curves()

COUNTERPARTIES: dict[str, dict[str, Any]] = {k: v.model_dump() for k, v in _cp().counterparties.items()}

# Chat handle -> counterparty code.
TRADER_DIRECTORY: dict[str, str] = _cp().trader_directory

# Handles that appear in chats but are not in the directory (new or external).
UNKNOWN_HANDLES = ["brokerdesk_77", "k.walsh_new", "trader_x9"]

OUR_TRADERS = ["jfox", "e.hart"]


def curve_price(product: str, tenor: str) -> float | None:
    """Curve mid for an outright tenor (MAR27) or a spread (MAR27/APR27, leg1 minus leg2)."""
    curve = FORWARD_CURVES.get(product)
    if curve is None:
        return None
    if "/" in tenor:
        a, b = tenor.split("/", 1)
        if a not in curve or b not in curve:
            return None
        return round(curve[a] - curve[b], 6)
    return curve.get(tenor)

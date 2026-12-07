"""Synthetic reference data: forward curves, contract specs and counterparties.

All names and prices are invented. Curves are as of TRADE_DATE and are only used to
sense-check extracted prices, so they need to be plausible, not real.
"""
from __future__ import annotations

TRADE_DATE = "2026-12-04"

MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
# Exchange month codes, used by traders as shorthand (e.g. H7 = MAR27).
MONTH_CODES = dict(zip("FGHJKMNQUVXZ", MONTHS))
TENORS = [f"{m}27" for m in MONTHS]  # curve runs JAN27 to DEC27

CONTRACT_SPECS: dict[str, dict] = {
    "BRENT": {"name": "ICE Brent", "unit": "USD/bbl", "lot_size": 1000, "lot_unit": "bbl",
              "tick": 0.01, "off_market_abs": 1.00, "front_price": 72.40, "monthly_roll": -0.38},
    "WTI": {"name": "WTI Light Sweet", "unit": "USD/bbl", "lot_size": 1000, "lot_unit": "bbl",
            "tick": 0.01, "off_market_abs": 1.00, "front_price": 68.15, "monthly_roll": -0.31},
    "GASOIL": {"name": "ICE Low Sulphur Gasoil", "unit": "USD/mt", "lot_size": 100, "lot_unit": "mt",
               "tick": 0.25, "off_market_abs": 15.0, "front_price": 688.50, "monthly_roll": -4.25},
    "TTF": {"name": "Dutch TTF Natural Gas", "unit": "EUR/MWh", "lot_size": 1, "lot_unit": "MW",
            "tick": 0.005, "off_market_abs": 1.50, "front_price": 37.80, "monthly_roll": -0.55},
    "HH": {"name": "Henry Hub Natural Gas", "unit": "USD/MMBtu", "lot_size": 10000, "lot_unit": "MMBtu",
           "tick": 0.001, "off_market_abs": 0.15, "front_price": 3.420, "monthly_roll": -0.045},
}

# Words traders use for each product.
PRODUCT_ALIASES: dict[str, list[str]] = {
    "BRENT": ["brent", "ice b", "brt", "b"],
    "WTI": ["wti", "cl"],
    "GASOIL": ["gasoil", "ice go", "go", "lsgo"],
    "TTF": ["ttf", "dutch gas"],
    "HH": ["hh", "henry", "ng"],
}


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

COUNTERPARTIES: dict[str, dict] = {
    "NGET": {"name": "Northgate Energy Trading Ltd", "status": "active"},
    "CALD": {"name": "Calder Commodities SA", "status": "active"},
    "HALY": {"name": "Halyard Petroleum Pte Ltd", "status": "active"},
    "FERN": {"name": "Fernhill Power & Gas BV", "status": "active"},
    "OSTR": {"name": "Ostrava Resources AG", "status": "suspended"},  # credit line pulled
}

# Chat handle -> counterparty code.
TRADER_DIRECTORY: dict[str, str] = {
    "jmercer_ngt": "NGET",
    "s.okafor": "NGET",
    "lucia.calder": "CALD",
    "pdumont_cc": "CALD",
    "wei.tan.hal": "HALY",
    "rk_halyard": "HALY",
    "a.lindqvist": "FERN",
    "tvdberg_fern": "FERN",
    "m.novak_ost": "OSTR",
}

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

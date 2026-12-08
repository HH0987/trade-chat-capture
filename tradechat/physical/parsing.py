"""Deterministic helpers for trader shorthand, exposed to the agent as MCP tools.

The model decides WHICH text is the agreed laycan or quantity; these functions turn that
text into exact values, so date arithmetic and unit conversion are never left to the model.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from .refdata import TRADE_DATE

CENTURY = 2000  # two-digit years in recaps ('25') are this century
CENTURY_CUTOFF = 100

MONTHS = {
    m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])
}
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def _month(word: str) -> int:
    return MONTHS[word[:3].lower()]


def _year_for(month: int, trade_date: date, explicit: str | None = None) -> int:
    if explicit:
        y = int(explicit)
        return y + CENTURY if y < CENTURY_CUTOFF else y
    # A month with no year is the next one on or after the trade date's month.
    return trade_date.year if month >= trade_date.month else trade_date.year + 1


def parse_quantity(text: str) -> dict[str, Any]:
    """'600kb' -> 600000 bbl; '1.2mb' -> 1200000 bbl; '30kt' / '30k mt' -> 30000 mt; '600,000 bbl'."""
    t = text.lower().replace(",", "").strip()
    if m := re.search(r"([\d.]+)\s*mb\b", t):
        return {"quantity": float(m.group(1)) * 1_000_000, "unit": "bbl"}
    if m := re.search(r"([\d.]+)\s*kb\b", t):
        return {"quantity": float(m.group(1)) * 1_000, "unit": "bbl"}
    if m := re.search(r"([\d.]+)\s*kt\b", t) or re.search(r"([\d.]+)\s*k\s*mt\b", t):
        return {"quantity": float(m.group(1)) * 1_000, "unit": "mt"}
    if m := re.search(r"([\d.]+)\s*(bbl|mt)\b", t):
        return {"quantity": float(m.group(1)), "unit": m.group(2)}
    return {"error": f"cannot read quantity from {text!r}"}


def parse_dates(text: str, trade_date: date = TRADE_DATE) -> dict[str, Any]:
    """Parse a date range in trader shorthand into ISO start and end.

    '12-14 Jan', 'Jan 12-14', '12/14 January', '30 Jan - 2 Feb', '8-10 January 2027'.
    """
    t = text.strip()
    if m := re.search(r"(\d{1,2})\s*([A-Za-z]{3,9})\s*-\s*(\d{1,2})\s*([A-Za-z]{3,9})(?:\s+(\d{2,4}))?", t):
        a, b = _month(m.group(2)), _month(m.group(4))
        yb = _year_for(b, trade_date, m.group(5))
        ya = yb - 1 if a > b else yb
        return {"start": date(ya, a, int(m.group(1))).isoformat(), "end": date(yb, b, int(m.group(3))).isoformat()}
    if m := re.search(r"(\d{1,2})\s*[-/]\s*(\d{1,2})\s+([A-Za-z]{3,9})(?:\s+(\d{2,4}))?", t):
        mo = _month(m.group(3))
        y = _year_for(mo, trade_date, m.group(4))
        return {"start": date(y, mo, int(m.group(1))).isoformat(), "end": date(y, mo, int(m.group(2))).isoformat()}
    if m := re.search(r"([A-Za-z]{3,9})\s+(\d{1,2})\s*-\s*(\d{1,2})", t):
        mo = _month(m.group(1))
        y = _year_for(mo, trade_date)
        return {"start": date(y, mo, int(m.group(2))).isoformat(), "end": date(y, mo, int(m.group(3))).isoformat()}
    return {"error": f"cannot read a date range from {text!r}"}


def parse_pricing_window(text: str, trade_date: date = TRADE_DATE) -> dict[str, Any]:
    """Pricing period shorthand -> structured window.

    '2-1-2 around BL' -> 2 quotes before, BL day, 2 after. '5 quotes after BL' / '5 days post BL
    (BL excluded)' -> 5 after, BL excluded. 'fixed pricing 18-27 Jan' -> fixed dates.
    'Jan avg' / 'average of January' -> month average.
    """
    t = text.lower()
    if m := re.search(r"(\d+)-1-(\d+)", t):
        return {
            "kind": "bl_window",
            "quotes_before": int(m.group(1)),
            "include_bl": True,
            "quotes_after": int(m.group(2)),
        }
    if m := re.search(r"(\d+)\s*(?:quotes|quotations|days)\s*(?:after|post)\s*bl", t):
        return {"kind": "bl_window", "quotes_before": 0, "include_bl": False, "quotes_after": int(m.group(1))}
    if "fixed" in t:
        d = parse_dates(re.sub(r"(?i)fixed( pricing| dates)?|priced", "", text), trade_date)
        return {"kind": "fixed_range", **d} if "start" in d else d
    if m := re.search(r"(?:average of |full month )?([a-z]{3,9})\s*(?:avg|average)?", t):
        if m.group(1)[:3] in MONTHS and ("avg" in t or "average" in t):
            mo = MONTHS[m.group(1)[:3]]
            return {"kind": "month_average", "month": f"{MON[mo - 1]}{str(_year_for(mo, trade_date))[2:]}"}
    return {"error": f"cannot read a pricing window from {text!r}"}


def parse_differential(text: str) -> dict[str, Any]:
    """'+0.55' -> 0.55; '-1.35' -> -1.35; '+55c' -> 0.55; '+8.25 $/mt' -> 8.25."""
    t = text.replace(" ", "")
    if m := re.search(r"([+-])(\d+)c\b", t):
        return {"differential": (1 if m.group(1) == "+" else -1) * int(m.group(2)) / 100}
    if m := re.search(r"([+-])(\d+(?:\.\d+)?)", t):
        return {"differential": (1 if m.group(1) == "+" else -1) * float(m.group(2))}
    return {"error": f"cannot read a differential from {text!r}"}

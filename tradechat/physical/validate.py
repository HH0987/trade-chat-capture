"""Deterministic checks for physical deals. The model extracts; these rules decide the flags.

Three kinds of check:
1. Deal rules: laycan logic, cargo size and tolerance, differential vs market, delivery basis
   vs port, pricing window vs laycan, counterparty status.
2. Evidence: every value the model filled must come with a quote that really appears in
   the thread (normalised for whitespace and case). Catches values the model made up.
3. Cross-check: terms read from the chat vs terms parsed from the recap email. Any
   difference is a RECAP_MISMATCH: someone must challenge the recap before it stands.
"""
from __future__ import annotations

import re


from ..refdata import COUNTERPARTIES, TRADER_DIRECTORY
from .refdata import DISCHARGE_PORTS, GRADES, TRADE_DATE
from .schema import (TERM_FIELDS, DealStatus, FixedRange, Incoterm, MonthAverage, PhysicalDeal,
                     PhysicalExtraction, Thread)

REQUIRED = ["side", "counterparty_trader", "grade", "quantity", "quantity_unit", "tolerance_pct",
            "tolerance_option", "incoterm", "laycan_start", "laycan_end", "price", "payment_days", "security",
            "gtc", "law"]
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def _f(flag: str, detail: str) -> dict:
    return {"flag": flag, "detail": detail}


def validate_deal(d: PhysicalDeal) -> list[dict]:
    if d.status == DealStatus.NOT_AGREED:
        return []
    out = []
    if d.status == DealStatus.SUBJECT:
        out.append(_f("SUBJECT_OPEN", "agreed subject to a condition that is still open"))
    missing = [f for f in REQUIRED if getattr(d, f) is None]
    if missing:
        out.append(_f("MISSING_FIELD", ", ".join(missing)))

    if d.counterparty_trader:
        code = TRADER_DIRECTORY.get(d.counterparty_trader)
        if code is None:
            out.append(_f("UNKNOWN_COUNTERPARTY", d.counterparty_trader))
        elif COUNTERPARTIES[code]["status"] != "active":
            out.append(_f("COUNTERPARTY_SUSPENDED", code))

    if d.laycan_start and d.laycan_end:
        if d.laycan_end < d.laycan_start:
            out.append(_f("LAYCAN_ORDER", "laycan ends before it starts"))
        elif (d.laycan_end - d.laycan_start).days > 5:
            out.append(_f("LAYCAN_WIDE", f"{(d.laycan_end - d.laycan_start).days + 1}-day laycan"))
        if d.laycan_start <= TRADE_DATE:
            out.append(_f("LAYCAN_PAST", f"laycan starts {d.laycan_start}, trade date {TRADE_DATE}"))

    g = GRADES.get(d.grade) if d.grade else None
    if d.grade and g is None:
        out.append(_f("UNKNOWN_GRADE", d.grade))
    if g:
        if d.quantity_unit and d.quantity_unit.value != g["unit"]:
            out.append(_f("QUANTITY_UNIT", f"{d.grade} trades in {g['unit']}"))
        if d.quantity and not (0.4 * g["typical_qty"] <= d.quantity <= 2.5 * g["typical_qty"]):
            out.append(_f("QUANTITY_SIZE", f"{d.quantity:,.0f} vs typical {g['typical_qty']:,}"))
        if d.price:
            if d.price.benchmark != g["benchmark"]:
                out.append(_f("BENCHMARK", f"{d.grade} usually prices off {g['benchmark']}"))
            if abs(d.price.differential - g["market_diff"]) > g["diff_limit"]:
                out.append(_f("OFF_MARKET_DIFF", f"{d.price.differential:+.2f} vs market {g['market_diff']:+.2f}"))
        if d.incoterm == Incoterm.FOB and d.load_port and d.load_port not in g["load_ports"]:
            out.append(_f("PORT", f"{d.grade} does not load at {d.load_port}"))
    if d.tolerance_pct is not None and d.tolerance_pct > 10:
        out.append(_f("TOLERANCE_HIGH", f"+/-{d.tolerance_pct:g}%"))
    if d.incoterm == Incoterm.FOB and not d.load_port:
        out.append(_f("PORT", "FOB deal with no load port"))
    if d.incoterm in (Incoterm.CIF, Incoterm.DES):
        if not d.discharge_port:
            out.append(_f("PORT", f"{d.incoterm.value} deal with no discharge port"))
        elif d.discharge_port not in DISCHARGE_PORTS:
            out.append(_f("PORT", f"unknown discharge port {d.discharge_port}"))

    if d.price and d.laycan_start:
        w = d.price.window
        if isinstance(w, FixedRange):
            if w.end < w.start or abs((w.start - d.laycan_start).days) > 45:
                out.append(_f("PRICING_WINDOW", f"fixed range {w.start}..{w.end} vs laycan {d.laycan_start}"))
        elif isinstance(w, MonthAverage):
            mi = MON.index(w.month[:3])
            if abs((mi - (d.laycan_start.month - 1)) % 12) not in (0, 1, 11):
                out.append(_f("PRICING_WINDOW", f"{w.month} average vs laycan {d.laycan_start}"))
    return out


# ---------------------------------------------------------------- evidence

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def check_evidence(x: PhysicalExtraction, thread: Thread) -> list[dict]:
    """Each filled term needs at least one quote, and every quote must appear in the thread."""
    if x.deal.status == DealStatus.NOT_AGREED:
        return []
    source = _norm(" ".join(m.text for m in thread.messages))
    out = []
    bad = [e.field for e in x.evidence if _norm(e.quote) not in source or len(_norm(e.quote)) < 2]
    if bad:
        out.append(_f("EVIDENCE_NOT_FOUND", ", ".join(sorted(set(bad)))))
    covered = {e.field.split(".")[0] for e in x.evidence}
    # The counterparty code comes from the directory, not the text, so it needs no quote.
    need = [f for f in TERM_FIELDS if f != "counterparty" and getattr(x.deal, f) is not None]
    uncovered = [f for f in need if f not in covered]
    if uncovered:
        out.append(_f("EVIDENCE_MISSING", ", ".join(uncovered)))
    return out


# ---------------------------------------------------------------- chat vs recap

COMPARE = ["side", "grade", "quantity", "quantity_unit", "tolerance_pct", "tolerance_option", "incoterm",
           "load_port", "discharge_port", "laycan_start", "laycan_end", "price", "payment_days", "security",
           "gtc", "law"]


def diff_fields(a: PhysicalDeal, b: PhysicalDeal) -> list[str]:
    out = []
    for f in COMPARE:
        x, y = getattr(a, f), getattr(b, f)
        if hasattr(x, "model_dump"):
            x = x.model_dump(mode="json")
        if hasattr(y, "model_dump"):
            y = y.model_dump(mode="json")
        if isinstance(x, float) or isinstance(y, float):
            if x is None or y is None or abs(x - y) > 1e-6:
                out.append(f)
        elif x != y:
            out.append(f)
    return out


def cross_check(chat_deal: PhysicalDeal, recap_deal: PhysicalDeal | None) -> list[dict]:
    if recap_deal is None or chat_deal.status == DealStatus.NOT_AGREED:
        return []
    fields = diff_fields(chat_deal, recap_deal)
    return [_f("RECAP_MISMATCH", ", ".join(fields))] if fields else []


def enrich(d: PhysicalDeal) -> PhysicalDeal:
    """Counterparty code is looked up in code from the handle, whatever the model said."""
    if d.counterparty_trader is None:
        return d
    return d.model_copy(update={"counterparty": TRADER_DIRECTORY.get(d.counterparty_trader)})

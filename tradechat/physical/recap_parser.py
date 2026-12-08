"""Deterministic parser for recap emails. No model involved.

Recaps are semi-structured ("Laycan: 8-10 January 2027"), so plain code can read them
exactly. That makes the recap an independent second source to check the model's reading
of the chat against. What it cannot know: anything agreed in chat after the recap, open
"subject to" conditions, or a recap that misstates what was agreed. That is why it is a
cross-check and not the answer.

Real recaps vary more than these synthetic ones; in production this parser would be
extended per counterparty template, and anything it cannot parse goes to the model.
"""

from __future__ import annotations

import re
from datetime import date

from .refdata import BENCHMARKS, GRADES, OUR_COMPANY
from .schema import (
    BLWindow,
    DealStatus,
    FixedRange,
    Incoterm,
    MonthAverage,
    PhysicalDeal,
    PriceFormula,
    PricingWindow,
    QtyUnit,
    Side,
    Thread,
    ThreadMessage,
    TolOption,
)

MONTHS = {
    m: i + 1
    for i, m in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ]
    )
}
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def find_recap(thread: Thread) -> ThreadMessage | None:
    """Return the last recap email in the thread, if there is one."""
    emails = [m for m in thread.messages if m.channel == "email" and re.search(r"(?im)^laycan:", m.text)]
    return emails[-1] if emails else None


def _fields(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z ]+):\s*(.+?)\s*$", line)
        if m:
            out[m.group(1).strip().lower()] = m.group(2)
    return out


def _laycan(s: str) -> tuple[date, date]:
    m = re.match(r"(\d{1,2})-(\d{1,2}) (\w+) (\d{4})$", s)
    if m:
        mo, y = MONTHS[m.group(3).lower()], int(m.group(4))
        return date(y, mo, int(m.group(1))), date(y, mo, int(m.group(2)))
    m = re.match(r"(\d{1,2}) (\w+) - (\d{1,2}) (\w+) (\d{4})$", s)
    if m:
        y = int(m.group(5))
        a, b = MONTHS[m.group(2).lower()], MONTHS[m.group(4).lower()]
        return date(y - (1 if a > b else 0), a, int(m.group(1))), date(y, b, int(m.group(3)))
    raise ValueError(f"laycan {s!r}")


def _window(s: str) -> PricingWindow:
    if m := re.search(r"(\d+)-1-(\d+) around BL", s):
        return BLWindow(quotes_before=int(m.group(1)), include_bl=True, quotes_after=int(m.group(2)))
    if m := re.search(r"Average of (\d+) quotations after BL", s):
        return BLWindow(quotes_before=0, include_bl=False, quotes_after=int(m.group(1)))
    if m := re.search(r"Fixed (\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2})", s):
        return FixedRange(start=date.fromisoformat(m.group(1)), end=date.fromisoformat(m.group(2)))
    if m := re.search(r"Monthly average (\w+) 20(\d\d)", s):
        return MonthAverage(month=f"{MON[MONTHS[m.group(1).lower()] - 1]}{m.group(2)}")
    raise ValueError(f"pricing period {s!r}")


class RecapParseError(ValueError):
    """A recap email was found but a field could not be read. The deal goes to a person."""


def _need(pattern: str, text: str | None, what: str) -> re.Match[str]:
    m = re.match(pattern, text or "")
    if m is None:
        raise RecapParseError(f"cannot read {what} from recap: {text!r}")
    return m


SECURITY = {"documentary lc": "LC", "standby lc": "SBLC", "open credit": "OPEN"}
LAWS = {"english": "English", "new york": "New York"}


def parse_recap(thread: Thread) -> PhysicalDeal | None:
    """Terms as stated in the last recap email in the thread.

    Returns None if there is no recap; raises RecapParseError if there is one we can't read.
    """
    email = find_recap(thread)
    if email is None:
        return None
    f = _fields(email.text)
    missing = [
        k
        for k in (
            "product",
            "quantity",
            "delivery",
            "laycan",
            "price",
            "pricing period",
            "payment",
            "security",
            "gtcs",
            "law",
        )
        if k not in f
    ]
    if missing:
        raise RecapParseError(f"recap is missing: {', '.join(missing)}")
    side = Side.BUY if f.get("buyer") == OUR_COMPANY else Side.SELL
    grade = next((k for k, g in GRADES.items() if g["name"].lower() == f["product"].lower()), None)

    q = _need(r"([\d,]+) (bbl|mt) \+/- ([\d.]+)% in (Buyer|Seller)'s option", f["quantity"], "quantity")
    inco, _, port = f["delivery"].partition(" ")
    if inco not in ("FOB", "CIF", "DES") or not port:
        raise RecapParseError(f"cannot read delivery from recap: {f['delivery']!r}")
    try:
        start, end = _laycan(f["laycan"])
        window = _window(f["pricing period"])
    except (ValueError, KeyError) as e:
        raise RecapParseError(str(e)) from e
    p = _need(r"(.+?) ([+-]) USD ([\d.]+)/(bbl|mt)$", f["price"], "price")
    bench = next((k for k, b in BENCHMARKS.items() if b["name"] == p.group(1)), None)
    if bench is None:
        raise RecapParseError(f"unknown benchmark in recap: {p.group(1)!r}")
    diff = float(p.group(3)) * (1 if p.group(2) == "+" else -1)
    pay = int(_need(r"(\d+) days after BL", f["payment"], "payment").group(1))
    security = SECURITY.get(f["security"].lower())
    law = LAWS.get(f["law"].lower())
    if security is None or law is None:
        raise RecapParseError(f"cannot read security/law from recap: {f['security']!r} / {f['law']!r}")
    others = [m.speaker for m in thread.messages if m.speaker != thread.our_trader]

    return PhysicalDeal(
        status=DealStatus.AGREED,
        side=side,
        counterparty_trader=others[0] if others else None,
        grade=grade,
        quantity=float(q.group(1).replace(",", "")),
        quantity_unit=QtyUnit(q.group(2)),
        tolerance_pct=float(q.group(3)),
        tolerance_option=TolOption(q.group(4).lower()),
        incoterm=Incoterm(inco),
        load_port=port if inco == "FOB" else None,
        discharge_port=port if inco != "FOB" else None,
        laycan_start=start,
        laycan_end=end,
        price=PriceFormula(benchmark=bench, window=window, differential=diff, per=QtyUnit(p.group(4))),
        payment_days=pay,
        security=security,  # type: ignore[arg-type]
        gtc=f["gtcs"],
        law=law,  # type: ignore[arg-type]
    )

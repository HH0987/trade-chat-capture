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
from collections.abc import Callable
from typing import Any

from ..refdata import COUNTERPARTIES, TRADER_DIRECTORY
from .refdata import BENCHMARKS, DISCHARGE_PORTS, GRADES, GTCS, TRADE_DATE
from .schema import DealStatus, Incoterm, PhysicalDeal, PhysicalExtraction, Thread

REQUIRED = [
    "side",
    "counterparty_trader",
    "grade",
    "quantity",
    "quantity_unit",
    "tolerance_pct",
    "tolerance_option",
    "incoterm",
    "laycan_start",
    "laycan_end",
    "price",
    "payment_days",
    "security",
    "gtc",
    "law",
]
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

# Market conventions behind the flags. Changing one changes what gets flagged for review.
MAX_LAYCAN_SPREAD_DAYS = 5  # wider than a 6-day window is unusual for a crude cargo
MIN_QTY_FACTOR = 0.4  # cargo smaller than 40% of the grade's typical size is suspicious
MAX_QTY_FACTOR = 2.5  # ...or larger than 2.5x
MAX_TOLERANCE_PCT = 10  # operational tolerance is normally 5-10%
MAX_PRICING_LAG_DAYS = 45  # a fixed pricing range should sit near the laycan
NEAR_MONTH_OFFSETS = (0, 1, 11)  # month-average pricing in the laycan month or either side
MIN_QUOTE_CHARS = 2  # a one-character 'quote' proves nothing
FLOAT_EPSILON = 1e-6  # numbers closer than this count as the same term

Flag = dict[str, str]
Rule = Callable[[PhysicalDeal], list[Flag]]


def _f(flag: str, detail: str) -> Flag:
    return {"flag": flag, "detail": detail}


# ---------------------------------------------------------------- deal rules
# Each rule looks at one aspect of the deal and returns its flags (empty if all is well).


def check_subject(d: PhysicalDeal) -> list[Flag]:
    """Flag a deal agreed 'subject to' a condition: it is not firm until that is lifted."""
    if d.status == DealStatus.SUBJECT:
        return [_f("SUBJECT_OPEN", "agreed subject to a condition that is still open")]
    return []


def check_required(d: PhysicalDeal) -> list[Flag]:
    """Every term a confirmation needs must be present."""
    missing = [f for f in REQUIRED if getattr(d, f) is None]
    return [_f("MISSING_FIELD", ", ".join(missing))] if missing else []


def check_counterparty(d: PhysicalDeal) -> list[Flag]:
    """Flag a counterparty trader who does not map to a known, active legal entity."""
    if not d.counterparty_trader:
        return []
    code = TRADER_DIRECTORY.get(d.counterparty_trader)
    if code is None:
        return [_f("UNKNOWN_COUNTERPARTY", d.counterparty_trader)]
    if COUNTERPARTIES[code]["status"] != "active":
        return [_f("COUNTERPARTY_SUSPENDED", code)]
    return []


def check_laycan(d: PhysicalDeal) -> list[Flag]:
    """Flag a loading window that runs backwards, is unusually wide, or has already started."""
    if not (d.laycan_start and d.laycan_end):
        return []
    out = []
    spread = (d.laycan_end - d.laycan_start).days
    if spread < 0:
        out.append(_f("LAYCAN_ORDER", "laycan ends before it starts"))
    elif spread > MAX_LAYCAN_SPREAD_DAYS:
        out.append(_f("LAYCAN_WIDE", f"{spread + 1}-day laycan"))
    if d.laycan_start <= TRADE_DATE:
        out.append(_f("LAYCAN_PAST", f"laycan starts {d.laycan_start}, trade date {TRADE_DATE}"))
    return out


def check_grade(d: PhysicalDeal) -> list[Flag]:
    """Size, unit, benchmark, differential and load port must fit the grade's normal market."""
    if not d.grade:
        return []
    g = GRADES.get(d.grade)
    if g is None:
        return [_f("UNKNOWN_GRADE", d.grade)]
    out = []
    if d.quantity_unit and d.quantity_unit.value != g["unit"]:
        out.append(_f("QUANTITY_UNIT", f"{d.grade} trades in {g['unit']}"))
    typical = g["typical_qty"]
    if d.quantity and not (MIN_QTY_FACTOR * typical <= d.quantity <= MAX_QTY_FACTOR * typical):
        out.append(_f("QUANTITY_SIZE", f"{d.quantity:,.0f} vs typical {typical:,}"))
    if d.price:
        if d.price.benchmark != g["benchmark"]:
            out.append(_f("BENCHMARK", f"{d.grade} usually prices off {g['benchmark']}"))
        if abs(d.price.differential - g["market_diff"]) > g["diff_limit"]:
            out.append(_f("OFF_MARKET_DIFF", f"{d.price.differential:+.2f} vs market {g['market_diff']:+.2f}"))
    if d.incoterm == Incoterm.FOB and d.load_port and d.load_port not in g["load_ports"]:
        out.append(_f("PORT", f"{d.grade} does not load at {d.load_port}"))
    return out


def check_gtc(d: PhysicalDeal) -> list[Flag]:
    """Flag general terms the desk does not recognise."""
    return [_f("UNKNOWN_GTC", d.gtc)] if d.gtc and d.gtc not in GTCS else []


def check_tolerance(d: PhysicalDeal) -> list[Flag]:
    """Quantity tolerance above the normal range needs a second look."""
    if d.tolerance_pct is not None and d.tolerance_pct > MAX_TOLERANCE_PCT:
        return [_f("TOLERANCE_HIGH", f"+/-{d.tolerance_pct:g}%")]
    return []


def check_ports(d: PhysicalDeal) -> list[Flag]:
    """FOB needs a load port; CIF and DES need a known discharge port."""
    if d.incoterm == Incoterm.FOB and not d.load_port:
        return [_f("PORT", "FOB deal with no load port")]
    if d.incoterm in (Incoterm.CIF, Incoterm.DES):
        if not d.discharge_port:
            return [_f("PORT", f"{d.incoterm.value} deal with no discharge port")]
        if d.discharge_port not in DISCHARGE_PORTS:
            return [_f("PORT", f"unknown discharge port {d.discharge_port}")]
    return []


def check_pricing_window(d: PhysicalDeal) -> list[Flag]:
    """Flag a pricing period that sits far from when the cargo loads."""
    if not (d.price and d.laycan_start):
        return []
    w = d.price.window
    if w.kind == "fixed_range" and w.start and w.end:
        if w.end < w.start or abs((w.start - d.laycan_start).days) > MAX_PRICING_LAG_DAYS:
            return [_f("PRICING_WINDOW", f"fixed range {w.start}..{w.end} vs laycan {d.laycan_start}")]
    elif w.kind == "month_average" and w.month:
        offset = (MON.index(w.month[:3]) - (d.laycan_start.month - 1)) % 12
        if offset not in NEAR_MONTH_OFFSETS:
            return [_f("PRICING_WINDOW", f"{w.month} average vs laycan {d.laycan_start}")]
    return []


DEAL_RULES: tuple[Rule, ...] = (
    check_subject,
    check_required,
    check_counterparty,
    check_laycan,
    check_grade,
    check_gtc,
    check_tolerance,
    check_ports,
    check_pricing_window,
)


def validate_deal(d: PhysicalDeal) -> list[Flag]:
    """Run every deal rule and collect the flags. Deals not yet agreed are not checked."""
    if d.status == DealStatus.NOT_AGREED:
        return []
    return [flag for rule in DEAL_RULES for flag in rule(d)]


# ---------------------------------------------------------------- evidence


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


# Evidence is checked per term, the way a person reads a recap: one quote such as
# "600kb +/-5% buyers opt" covers the quantity, its unit, the tolerance and whose option it is.
TERMS: dict[str, tuple[str, ...]] = {
    "side": ("side",),
    "counterparty": ("counterparty_trader",),
    "grade": ("grade",),
    "quantity": ("quantity", "quantity_unit", "tolerance_pct", "tolerance_option"),
    "delivery": ("incoterm", "load_port", "discharge_port"),
    "laycan": ("laycan_start", "laycan_end"),
    "price": ("price",),
    "payment": ("payment_days", "security"),
    "gtc": ("gtc",),
    "law": ("law",),
}
FIELD_TO_TERM = {f: t for t, fs in TERMS.items() for f in fs}
# The side is a conclusion (who offered the cargo) and the counterparty is the message sender,
# not text in the chat; neither needs a quote.
NO_QUOTE_NEEDED = {"side", "counterparty"}


def _term(field: str) -> str | None:
    head = field.split(".")[0].strip().lower()
    return head if head in TERMS else FIELD_TO_TERM.get(head)


def check_evidence(x: PhysicalExtraction, thread: Thread) -> list[dict[str, Any]]:
    """Every filled term needs a quote, and every quote must appear verbatim in the thread."""
    if x.deal.status == DealStatus.NOT_AGREED:
        return []
    # Match against the thread as the model saw it (with speaker labels and email markers),
    # so a quote like "e.hart: done at +0.75" is found.
    source = _norm(thread.render())
    out = []
    bad = [e.field for e in x.evidence if _norm(e.quote) not in source or len(_norm(e.quote)) < MIN_QUOTE_CHARS]
    if bad:
        out.append(_f("EVIDENCE_NOT_FOUND", ", ".join(sorted(set(bad)))))
    covered = {_term(e.field) for e in x.evidence if e.field not in bad}
    filled = {t for t, fs in TERMS.items() if any(getattr(x.deal, f) is not None for f in fs)}
    uncovered = sorted(filled - covered - NO_QUOTE_NEEDED)
    if uncovered:
        out.append(_f("EVIDENCE_MISSING", ", ".join(uncovered)))
    return out


# ---------------------------------------------------------------- chat vs recap

COMPARE = [
    "side",
    "grade",
    "quantity",
    "quantity_unit",
    "tolerance_pct",
    "tolerance_option",
    "incoterm",
    "load_port",
    "discharge_port",
    "laycan_start",
    "laycan_end",
    "price",
    "payment_days",
    "security",
    "gtc",
    "law",
]


def diff_fields(a: PhysicalDeal, b: PhysicalDeal) -> list[str]:
    """Names of the terms where two readings of a deal differ."""
    out = []
    for f in COMPARE:
        x, y = getattr(a, f), getattr(b, f)
        if hasattr(x, "model_dump"):
            x = x.model_dump(mode="json")
        if hasattr(y, "model_dump"):
            y = y.model_dump(mode="json")
        if isinstance(x, float) or isinstance(y, float):
            if x is None or y is None or abs(x - y) > FLOAT_EPSILON:
                out.append(f)
        elif x != y:
            out.append(f)
    return out


def cross_check(chat_deal: PhysicalDeal, recap_deal: PhysicalDeal | None) -> list[dict[str, Any]]:
    """Flag any term where the chat and the recap email disagree."""
    if recap_deal is None or chat_deal.status == DealStatus.NOT_AGREED:
        return []
    fields = diff_fields(chat_deal, recap_deal)
    return [_f("RECAP_MISMATCH", ", ".join(fields))] if fields else []


def _canon_gtc(name: str | None) -> str | None:
    """Map a written GTC reference to the known name: 'BP 2015', 'bp gtcs 2015' -> 'BP 2015 GTCs'."""
    if not name:
        return name
    words = set(re.findall(r"[a-z]+|\d+", name.lower())) - {"gtc", "gtcs", "general", "terms", "and", "conditions"}
    for known in GTCS:
        kw = set(re.findall(r"[a-z]+|\d+", known.lower())) - {"gtc", "gtcs"}
        if words and words == kw:
            return known
    return name


def _canon_benchmark(code: str) -> str:
    """Map a benchmark written loosely ('CIF_NWE_ULSD', 'Dated', 'DTD') to the known code, if exactly one fits."""
    if code in BENCHMARKS:
        return code
    words = set(re.findall(r"[a-z0-9]+", code.lower())) - {"platts", "brent"}
    if words & {"dated", "dtd"}:
        return "DATED_BRENT"
    fits = [
        k for k, b in BENCHMARKS.items() if words and words <= set(re.findall(r"[a-z0-9]+", f"{k} {b['name']}".lower()))
    ]
    return fits[0] if len(fits) == 1 else code


def enrich(d: PhysicalDeal) -> PhysicalDeal:
    """Resolve names and codes in code, whatever the model said.

    Sets the counterparty code from the chat handle, maps the benchmark to its standard code, and
    checks the GTC name against the known list (unknown names stay as written and get flagged).
    """
    upd: dict[str, Any] = {"gtc": _canon_gtc(d.gtc)}
    if d.price is not None:
        upd["price"] = d.price.model_copy(update={"benchmark": _canon_benchmark(d.price.benchmark)})
    if d.counterparty_trader is not None:
        upd["counterparty"] = TRADER_DIRECTORY.get(d.counterparty_trader)
    return d.model_copy(update=upd)

"""Physical cargo deal: the terms a recap would carry, as a validated structure.

Modelled on how recaps are written in the market: grade, quantity with operational
tolerance and whose option it is, delivery basis and port, laycan, a pricing formula
(benchmark + averaging window + differential), payment, security, GTCs and law.
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ..schema import blank_to_none


class DealStatus(str, Enum):
    """Where the negotiation ended: agreed, agreed subject to a condition, or not agreed."""

    AGREED = "agreed"  # firm deal, no open conditions
    SUBJECT = "subject"  # agreed subject to a condition still open at the end (credit, vessel, management)
    NOT_AGREED = "not_agreed"  # negotiation ended without a deal, or a condition failed


class Side(str, Enum):
    """Whether we buy or sell the cargo."""

    BUY = "buy"
    SELL = "sell"


class Incoterm(str, Enum):
    """Delivery basis: who arranges the ship and where risk passes."""

    FOB = "FOB"  # buyer's vessel loads at seller's port; title/risk at loading
    CIF = "CIF"  # seller ships and insures to discharge port
    DES = "DES"  # delivered ex ship at discharge port


class QtyUnit(str, Enum):
    """Unit the cargo size is quoted in."""

    BBL = "bbl"
    MT = "mt"


class TolOption(str, Enum):
    """Who chooses the final quantity within the tolerance."""

    BUYER = "buyer"
    SELLER = "seller"


class PricingWindow(BaseModel):
    """How the benchmark is averaged.

    One flat object (not a union) so every model provider's
    schema format can express it; `kind` says which fields apply.

    bl_window:     quotes around the bill of lading date. 2-1-2 = 2 before, BL day, 2 after.
    fixed_range:   every quotation between two calendar dates, both included.
    month_average: every quotation in a calendar month, e.g. JAN27.
    """

    kind: Literal["bl_window", "fixed_range", "month_average"]
    quotes_before: int | None = Field(default=None, ge=0, le=10, description="bl_window only")
    include_bl: bool | None = Field(default=None, description="bl_window only: is the BL day itself priced")
    quotes_after: int | None = Field(default=None, ge=0, le=10, description="bl_window only")
    start: date | None = Field(default=None, description="fixed_range only")
    end: date | None = Field(default=None, description="fixed_range only")
    month: str | None = Field(
        default=None,
        pattern=r"^(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}$",
        description="month_average only, e.g. JAN27",
    )

    @model_validator(mode="after")
    def _fields_match_kind(self) -> PricingWindow:
        need = {
            "bl_window": ("quotes_before", "include_bl", "quotes_after"),
            "fixed_range": ("start", "end"),
            "month_average": ("month",),
        }[self.kind]
        missing = [f for f in need if getattr(self, f) is None]
        if missing:
            raise ValueError(f"{self.kind} needs {', '.join(missing)}")
        for f in ("quotes_before", "include_bl", "quotes_after", "start", "end", "month"):
            if f not in need:
                object.__setattr__(self, f, None)
        return self


def BLWindow(quotes_before: int, include_bl: bool, quotes_after: int) -> PricingWindow:  # noqa: N802
    """Pricing on quotes around the bill of lading date, e.g. 2-1-2."""
    return PricingWindow(
        kind="bl_window", quotes_before=quotes_before, include_bl=include_bl, quotes_after=quotes_after
    )


def FixedRange(start: date, end: date) -> PricingWindow:  # noqa: N802
    """Pricing averaged over fixed calendar dates."""
    return PricingWindow(kind="fixed_range", start=start, end=end)


def MonthAverage(month: str) -> PricingWindow:  # noqa: N802
    """Pricing averaged over a calendar month."""
    return PricingWindow(kind="month_average", month=month)


class PriceFormula(BaseModel):
    """Benchmark plus or minus a differential, averaged over a pricing window."""

    benchmark: str = Field(description="Benchmark code, e.g. DATED_BRENT (see list_benchmarks)")
    window: PricingWindow
    differential: float = Field(description="Premium (+) or discount (-) to the benchmark average")
    currency: Literal["USD"] = "USD"
    per: QtyUnit = Field(description="Differential is per bbl or per mt")


TERM_FIELDS = [
    "side",
    "counterparty_trader",
    "counterparty",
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


class PhysicalDeal(BaseModel):
    """The agreed terms of a physical cargo deal: what, how much, when, where, price and contract."""

    _no_placeholders = field_validator("*", mode="before")(blank_to_none)

    status: DealStatus
    side: Side | None = Field(default=None, description="Our side: buy or sell")
    counterparty_trader: str | None = None
    counterparty: str | None = None
    grade: str | None = Field(default=None, description="Grade code, e.g. FORTIES (see list_grades)")
    quantity: float | None = Field(default=None, gt=0, description="Nominal quantity, e.g. 600000")
    quantity_unit: QtyUnit | None = None
    tolerance_pct: float | None = Field(default=None, ge=0, le=20, description="Operational tolerance, +/- percent")
    tolerance_option: TolOption | None = None
    incoterm: Incoterm | None = None
    load_port: str | None = None
    discharge_port: str | None = None
    laycan_start: date | None = None
    laycan_end: date | None = None
    price: PriceFormula | None = None
    payment_days: int | None = Field(default=None, ge=0, le=120, description="Days after BL date")
    security: Literal["LC", "SBLC", "OPEN"] | None = None
    gtc: str | None = None
    law: Literal["English", "New York"] | None = None

    @model_validator(mode="after")
    def _no_terms_without_deal(self) -> PhysicalDeal:
        if self.status == DealStatus.NOT_AGREED:
            for f in TERM_FIELDS:
                object.__setattr__(self, f, None)
        return self


class Evidence(BaseModel):
    """A quote from the thread that supports one extracted term."""

    field: str = Field(description="Deal field name, e.g. laycan_start or price.differential")
    quote: str = Field(description="Exact text copied from the thread that states this value")


class PhysicalExtraction(BaseModel):
    """What the agent returns: the deal plus a quote from the thread for each field it filled."""

    deal: PhysicalDeal
    evidence: list[Evidence] = Field(default_factory=list)


# --- the input: a negotiation thread across chat and email ---


class ThreadMessage(BaseModel):
    """One chat message or email in a negotiation thread."""

    ts: str
    channel: Literal["chat", "email"]
    speaker: str
    text: str


class Thread(BaseModel):
    """A full negotiation: chat messages and emails between two traders."""

    thread_id: str
    trade_date: date
    our_trader: str
    our_company: str
    messages: list[ThreadMessage]

    def render(self) -> str:
        """Render the thread as the model sees it, with speakers and email markers.

        Evidence quotes are checked against this text.
        """
        lines = [f"trade_date: {self.trade_date}", f"our_trader: {self.our_trader} ({self.our_company})", "thread:"]
        for m in self.messages:
            if m.channel == "email":
                lines.append(f"[{m.ts}] EMAIL from {m.speaker}:\n{m.text}\n[end of email]")
            else:
                lines.append(f"[{m.ts}] {m.speaker}: {m.text}")
        return "\n".join(lines)

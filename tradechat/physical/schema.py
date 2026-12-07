"""Physical cargo deal: the terms a recap would carry, as a validated structure.

Modelled on how recaps are written in the market: grade, quantity with operational
tolerance and whose option it is, delivery basis and port, laycan, a pricing formula
(benchmark + averaging window + differential), payment, security, GTCs and law.
"""
from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator


class DealStatus(str, Enum):
    AGREED = "agreed"            # firm deal, no open conditions
    SUBJECT = "subject"          # agreed subject to a condition still open at the end (credit, vessel, management)
    NOT_AGREED = "not_agreed"    # negotiation ended without a deal, or a condition failed


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class Incoterm(str, Enum):
    FOB = "FOB"   # buyer's vessel loads at seller's port; title/risk at loading
    CIF = "CIF"   # seller ships and insures to discharge port
    DES = "DES"   # delivered ex ship at discharge port


class QtyUnit(str, Enum):
    BBL = "bbl"
    MT = "mt"


class TolOption(str, Enum):
    BUYER = "buyer"
    SELLER = "seller"


class PricingWindow(BaseModel):
    """How the benchmark is averaged. One flat object (not a union) so every model provider's
    schema format can express it; `kind` says which fields apply.

    bl_window:     quotes around the bill of lading date. 2-1-2 = 2 before, BL day, 2 after.
    fixed_range:   every quotation between two calendar dates, both included.
    month_average: every quotation in a calendar month, e.g. JAN27.
    """
    kind: Literal["bl_window", "fixed_range", "month_average"]
    quotes_before: Optional[int] = Field(default=None, ge=0, le=10, description="bl_window only")
    include_bl: Optional[bool] = Field(default=None, description="bl_window only: is the BL day itself priced")
    quotes_after: Optional[int] = Field(default=None, ge=0, le=10, description="bl_window only")
    start: Optional[date] = Field(default=None, description="fixed_range only")
    end: Optional[date] = Field(default=None, description="fixed_range only")
    month: Optional[str] = Field(default=None, pattern=r"^(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}$",
                                 description="month_average only, e.g. JAN27")

    @model_validator(mode="after")
    def _fields_match_kind(self) -> "PricingWindow":
        need = {"bl_window": ("quotes_before", "include_bl", "quotes_after"),
                "fixed_range": ("start", "end"), "month_average": ("month",)}[self.kind]
        missing = [f for f in need if getattr(self, f) is None]
        if missing:
            raise ValueError(f"{self.kind} needs {', '.join(missing)}")
        for f in ("quotes_before", "include_bl", "quotes_after", "start", "end", "month"):
            if f not in need:
                object.__setattr__(self, f, None)
        return self


def BLWindow(quotes_before: int, include_bl: bool, quotes_after: int) -> PricingWindow:  # noqa: N802
    return PricingWindow(kind="bl_window", quotes_before=quotes_before, include_bl=include_bl, quotes_after=quotes_after)


def FixedRange(start: date, end: date) -> PricingWindow:  # noqa: N802
    return PricingWindow(kind="fixed_range", start=start, end=end)


def MonthAverage(month: str) -> PricingWindow:  # noqa: N802
    return PricingWindow(kind="month_average", month=month)


class PriceFormula(BaseModel):
    benchmark: str = Field(description="Benchmark code, e.g. DATED_BRENT (see list_benchmarks)")
    window: PricingWindow
    differential: float = Field(description="Premium (+) or discount (-) to the benchmark average")
    currency: Literal["USD"] = "USD"
    per: QtyUnit = Field(description="Differential is per bbl or per mt")


TERM_FIELDS = ["side", "counterparty_trader", "counterparty", "grade", "quantity", "quantity_unit",
               "tolerance_pct", "tolerance_option", "incoterm", "load_port", "discharge_port",
               "laycan_start", "laycan_end", "price", "payment_days", "security", "gtc", "law"]


class PhysicalDeal(BaseModel):
    status: DealStatus
    side: Optional[Side] = Field(default=None, description="Our side: buy or sell")
    counterparty_trader: Optional[str] = None
    counterparty: Optional[str] = None
    grade: Optional[str] = Field(default=None, description="Grade code, e.g. FORTIES (see list_grades)")
    quantity: Optional[float] = Field(default=None, gt=0, description="Nominal quantity, e.g. 600000")
    quantity_unit: Optional[QtyUnit] = None
    tolerance_pct: Optional[float] = Field(default=None, ge=0, le=20, description="Operational tolerance, +/- percent")
    tolerance_option: Optional[TolOption] = None
    incoterm: Optional[Incoterm] = None
    load_port: Optional[str] = None
    discharge_port: Optional[str] = None
    laycan_start: Optional[date] = None
    laycan_end: Optional[date] = None
    price: Optional[PriceFormula] = None
    payment_days: Optional[int] = Field(default=None, ge=0, le=120, description="Days after BL date")
    security: Optional[Literal["LC", "SBLC", "OPEN"]] = None
    gtc: Optional[str] = None
    law: Optional[Literal["English", "New York"]] = None

    @model_validator(mode="after")
    def _no_terms_without_deal(self) -> "PhysicalDeal":
        if self.status == DealStatus.NOT_AGREED:
            for f in TERM_FIELDS:
                object.__setattr__(self, f, None)
        return self


class Evidence(BaseModel):
    field: str = Field(description="Deal field name, e.g. laycan_start or price.differential")
    quote: str = Field(description="Exact text copied from the thread that states this value")


class PhysicalExtraction(BaseModel):
    """What the agent returns: the deal plus a quote from the thread for each field it filled."""
    deal: PhysicalDeal
    evidence: list[Evidence] = Field(default_factory=list)


# --- the input: a negotiation thread across chat and email ---

class ThreadMessage(BaseModel):
    ts: str
    channel: Literal["chat", "email"]
    speaker: str
    text: str


class Thread(BaseModel):
    thread_id: str
    trade_date: date
    our_trader: str
    our_company: str
    messages: list[ThreadMessage]

    def render(self) -> str:
        lines = [f"trade_date: {self.trade_date}", f"our_trader: {self.our_trader} ({self.our_company})", "thread:"]
        for m in self.messages:
            if m.channel == "email":
                lines.append(f"[{m.ts}] EMAIL from {m.speaker}:\n{m.text}\n[end of email]")
            else:
                lines.append(f"[{m.ts}] {m.speaker}: {m.text}")
        return "\n".join(lines)

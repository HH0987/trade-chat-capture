"""Physical cargo deal: the terms a recap would carry, as a validated structure.

Modelled on how recaps are written in the market: grade, quantity with operational
tolerance and whose option it is, delivery basis and port, laycan, a pricing formula
(benchmark + averaging window + differential), payment, security, GTCs and law.
"""
from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Annotated, Literal, Optional, Union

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


class BLWindow(BaseModel):
    """Average of quotations around the bill of lading date. 2-1-2 = 2 before, BL day, 2 after."""
    kind: Literal["bl_window"] = "bl_window"
    quotes_before: int = Field(ge=0, le=10)
    include_bl: bool
    quotes_after: int = Field(ge=0, le=10)


class FixedRange(BaseModel):
    """Average over fixed calendar dates, both included."""
    kind: Literal["fixed_range"] = "fixed_range"
    start: date
    end: date


class MonthAverage(BaseModel):
    """Average of all quotations in a calendar month, e.g. JAN27."""
    kind: Literal["month_average"] = "month_average"
    month: str = Field(pattern=r"^(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}$")


PricingWindow = Annotated[Union[BLWindow, FixedRange, MonthAverage], Field(discriminator="kind")]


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

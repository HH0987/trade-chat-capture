"""Reads a physical cargo negotiation into a deal with one model call.

The model fills the deal and quotes the thread for every term it fills. The grade, port and
benchmark lists it needs are in the prompt, so there are no tool calls. Code then re-reads
quantity, laycan and pricing window from the quoted words with the same parsers the desk uses,
fixes names and codes (``enrich``), and the rules and evidence checks decide what a person sees.
"""

from __future__ import annotations

from typing import Any

from ..llm import DEFAULT_MODEL, Reader, run_many
from . import parsing
from .refdata import BENCHMARKS, DISCHARGE_PORTS, GRADES
from .schema import PhysicalExtraction, PricingWindow, QtyUnit, Thread
from .validate import enrich

REFERENCE = (
    "\n\nGrades (code: name, unit, benchmark, FOB load ports):\n"
    + "\n".join(
        f"- {k}: {g['name']}, {g['unit']}, {g['benchmark']}, {', '.join(g['load_ports'])}" for k, g in GRADES.items()
    )
    + "\nDischarge ports: "
    + ", ".join(DISCHARGE_PORTS)
    + "\nBenchmarks: "
    + ", ".join(f"{k} ({v.get('name', k)})" for k, v in BENCHMARKS.items())
)

SYSTEM_PROMPT = (
    """You are a deal-capture analyst on a physical oil trading desk. You read a negotiation
thread (instant messages and emails) between our trader and a counterparty and record the deal
that was actually agreed. Recording a deal that was not agreed is the worst possible error.

Status
- agreed: both sides agreed firm terms and nothing left it open or undone.
- subject: agreed "subject to" a condition (credit, vessel acceptance, management) that is still
  open at the end of the thread.
- not_agreed: no agreement, or a "subject to" condition failed. Leave every other field null.
- A condition that is later lifted ("subs lifted", "credit approved") makes the deal agreed.

Which terms count
- The terms agreed in chat are the deal. A recap email is the other side's summary of it.
- If the recap contradicts what was agreed in chat, record the chat terms.
- If a term is changed in chat after the recap and both sides agree, record the new term.
- The agreed differential is the last one both sides accepted, not the first offer.
- Ignore small talk, including any dates or numbers in it.

Our side: our_trader's company buys or sells. The seller is the one offering the cargo.

Conventions
- Quantity "600kb" = 600000 bbl, "1.2mb" = 1200000 bbl, "30kt" = 30000 mt. Tolerance "+/-5% buyers opt"
  means tolerance_pct 5, tolerance_option buyer.
- Laycan "12-14 Jan" = laycan_start and laycan_end; a month with no year is the next one on or after
  the trade date. Delivery "FOB Hound Point" = incoterm FOB, load_port Hound Point;
  "CIF Rotterdam" / "DES Rotterdam" = discharge_port Rotterdam.
- Price: benchmark code from the list below ("Dated"/"DTD" = DATED_BRENT). Pricing window
  "2-1-2 around BL" = bl_window 2 before, BL day, 2 after; "fixed pricing 18-27 Jan" = fixed_range;
  "Jan avg" = month_average. Differential "+55c" = 0.55. price.per is bbl for crude grades, mt for products.
- Payment "BL+30" / "30 days after BL" = payment_days 30. Security: LC, SBLC or OPEN (open credit).
- Grade code from the list below. counterparty_trader is the other side's chat handle; leave
  counterparty null (it is filled in from the handle afterwards).
- Code re-reads quantity, laycan and pricing window from your evidence quotes, so quote the exact
  words that state them.

Evidence: for every field you fill, add an evidence item with the field name (use "price" for the
pricing formula) and a short quote copied exactly, character for character, from the thread text
that states it. Quote the message where it was agreed or last changed. Never paraphrase a quote.
"""
    + REFERENCE
)


def _reread_one(f: str, q: str, d: Any, thread: Thread) -> dict[str, Any]:
    """Parse one evidence quote into the field it supports, or nothing."""
    if f == "quantity" and (r := parsing.parse_quantity(q)).get("quantity"):
        return {"quantity": r["quantity"], "quantity_unit": QtyUnit(r["unit"])}
    if f in ("laycan_start", "laycan_end", "laycan") and (r := parsing.parse_dates(q, thread.trade_date)).get("start"):
        return {"laycan_start": r["start"], "laycan_end": r["end"]}
    if f in ("price", "price.window") and d.price is not None:
        r = parsing.parse_pricing_window(q, thread.trade_date)
        if r.get("kind"):
            return {"price": d.price.model_copy(update={"window": PricingWindow.model_validate(r)})}
    return {}


def reread(x: PhysicalExtraction, thread: Thread) -> PhysicalExtraction:
    """Re-read quantity, laycan and pricing window from the model's quotes; code wins where it can parse."""
    d = x.deal
    upd: dict[str, Any] = {}
    for ev in x.evidence:
        try:
            upd |= _reread_one(ev.field, ev.quote, d, thread)
        except (KeyError, ValueError, IndexError):  # a quote the parser can't read: keep the model's value
            continue
    try:
        deal = type(d).model_validate({**d.model_dump(), **upd})
    except ValueError:  # a re-read value that breaks the schema: keep the model's reading
        deal = d
    return x.model_copy(update={"deal": enrich(deal)})


class PhysicalReader(Reader[PhysicalExtraction]):
    """Reads a cargo negotiation into a PhysicalDeal, quoting the evidence for each term."""

    def __init__(self, model_name: str = DEFAULT_MODEL, model: Any = None):
        super().__init__(SYSTEM_PROMPT, PhysicalExtraction, model_name, model)

    async def extract(self, thread: Thread) -> tuple[PhysicalExtraction, dict[str, Any]]:
        """Read one thread, then re-read and normalise in code."""
        x, meta = await self.run(thread.render())
        return reread(x, thread), meta


async def extract_many(
    threads: list[Thread], model: str = DEFAULT_MODEL, concurrency: int | None = None
) -> list[tuple[PhysicalExtraction | None, dict[str, Any]]]:
    """Read a batch of threads. Failed items come back as (None, meta with "error")."""
    out = await run_many(PhysicalReader(model), [t.render() for t in threads], concurrency)
    return [((reread(x, t) if x else None), meta) for (x, meta), t in zip(out, threads, strict=True)]

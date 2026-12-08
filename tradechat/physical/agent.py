"""LLM agent that reads a physical negotiation thread and returns the deal with evidence.

The model's job is judgement: which message holds the agreed terms, whether a condition was
lifted, whether a later chat message overrides the recap. Exact conversions (dates, units,
pricing windows, differentials) go through the MCP parsing tools, and every value must be
backed by a quote that code later checks against the thread.
"""

from __future__ import annotations

from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient

from ..mcp_agent import DEFAULT_MODEL, MCPAgent, run_many, stdio_client
from .schema import PhysicalExtraction, Thread
from .validate import enrich

SYSTEM_PROMPT = """You are a deal-capture analyst on a physical oil trading desk. You read a negotiation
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

Conventions and tools (use the tools rather than converting by hand)
- Quantity "600kb", "1.2mb", "30kt": parse_quantity. Tolerance "+/-5% buyers opt" means
  tolerance_pct 5, tolerance_option buyer.
- Laycan "12-14 Jan": parse_dates. Delivery "FOB Hound Point" = incoterm FOB, load_port Hound Point;
  "CIF Rotterdam" / "DES Rotterdam" = discharge_port Rotterdam.
- Price: benchmark code from list_benchmarks ("Dated"/"DTD" = DATED_BRENT); pricing window via
  parse_pricing_window and use its output as price.window; differential via parse_differential;
  price.per is bbl for crude grades and mt for products.
- Payment "BL+30" / "30 days after BL" = payment_days 30. Security: LC, SBLC or OPEN (open credit).
- Grade code from list_grades. Counterparty: the other side's chat handle in counterparty_trader;
  use lookup_counterparty for counterparty, null if not found.

Evidence: for every field you fill, add an evidence item with the field name (use "price" for the
pricing formula) and a short quote copied exactly, character for character, from the thread text
that states it. Quote the message where it was agreed or last changed. Never paraphrase a quote.

Finally call check_deal on your deal. Its flags are for a person; never change agreed terms because
of them."""


def physical_client() -> MultiServerMCPClient:
    """MCP client for the physical deal server."""
    return stdio_client("desk-physical", "mcp_server.physical_server")


class PhysicalAgent(MCPAgent[PhysicalExtraction]):
    """Reads a cargo negotiation into a PhysicalDeal, quoting the evidence for each term."""

    server_name = "desk-physical"
    system_prompt = SYSTEM_PROMPT
    response_format = PhysicalExtraction

    def client(self) -> MultiServerMCPClient:
        """MCP client for the physical deal server."""
        return physical_client()

    async def extract(self, thread: Thread) -> tuple[PhysicalExtraction, dict[str, Any]]:
        """Extract one thread and normalise names and codes in the deal."""
        x, meta = await self.run(thread.render())
        return x.model_copy(update={"deal": enrich(x.deal)}), meta


async def extract_many(
    threads: list[Thread], model: str = DEFAULT_MODEL, concurrency: int | None = None
) -> list[tuple[PhysicalExtraction | None, dict[str, Any]]]:
    """Extract a batch of threads over one MCP session."""
    out = await run_many(PhysicalAgent(model), [t.render() for t in threads], concurrency)
    return [((x.model_copy(update={"deal": enrich(x.deal)}) if x else None), meta) for x, meta in out]

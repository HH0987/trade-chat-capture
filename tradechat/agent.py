"""LangChain agent that reads a trader chat and returns a structured trade ticket.

The agent gets its tools from the desk-refdata MCP server (mcp_server/server.py) over one
persistent stdio session per run, so the same tools also work from Claude Desktop or any
other MCP client. It returns a TradeTicket through structured output. Deterministic code
then resolves the counterparty code (tradechat.validate.enrich) and decides the flags.

Model is set with TRADECHAT_MODEL, e.g. "anthropic:claude-sonnet-5-5" or "openai:gpt-5.1".
"""

from __future__ import annotations

from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient

from .mcp_agent import DEFAULT_MODEL, ROOT, MCPAgent, run_many, stdio_client

__all__ = ["DEFAULT_MODEL", "ROOT", "TicketAgent", "extract_many", "mcp_client", "render_chat"]
from .schema import Chat, TradeTicket
from .validate import enrich

SYSTEM_PROMPT = """You are a middle-office assistant on a commodities trading desk. You read an
instant-message chat between our trader and a counterparty trader and produce the trade
ticket that should be booked. Precision matters more than completeness: a ticket booked
for a trade that never happened is the worst possible error.

Conventions on this desk:
- Side is always from OUR desk's point of view (the "our_trader" handle).
- The quoting side (maker) shows a two-way price "bid/offer". "72.40/45" means bid 72.40, offer 72.45.
- The taker says "mine" / "lift" / "pay" to BUY at the offer, or "yours" / "hit" / "sell" to SELL at the bid.
  Always set side by calling our_side with the handle that sent the taking message, the word they
  used, and our_trader. Do not work the side out yourself; it is easy to flip.
- Product: call normalise_product on the product word as written (e.g. "cl", "b", "go", "henry").
- Shorthand prices: "mine at 45" after a quote of 72.40/72.45 means 72.45.
- Calendar spreads (e.g. H7/J7, Mar/Apr) are quoted as first leg minus second leg; buying the
  spread means buying the first leg. Report the spread price as a number (e.g. +0.45 -> 0.45).
- Volume is in exchange lots. Use get_contract_spec to convert: Brent/WTI "50kb" = 50 lots;
  Gasoil "5kt" = 50 lots (100 mt per lot); TTF "25MW" = 25 lots.
- Tenors are canonical MON+YY, e.g. MAR27, spreads MAR27/APR27. Use normalise_tenor for
  month codes and bare month names.
- A trade is DONE only if the maker confirms ("done", "deal", "agreed", or confirms an amendment).
  An amendment both sides agree to replaces the original size or price; a refused amendment
  changes nothing. If the trade is cancelled and not re-done, status is CANCELLED. If a
  cancelled trade is re-done, status is DONE with the re-done terms. Indications, "will come
  back", "too wide" and unanswered asks are DISCUSSED.
- For CANCELLED and DISCUSSED chats, leave every field except status null.
- Fill counterparty_trader with the other side's exact chat handle. Use lookup_counterparty to
  fill counterparty; if the handle is not found, leave it null and never invent a code.
  (The desk re-resolves the code from the handle in code afterwards.)
- Ignore small talk, including any numbers in it.
- Report the price and size that were actually agreed, even if they look wrong. Then call
  check_ticket on your draft; its flags go to a human, you do not change the terms because of them.
"""


def render_chat(chat: Chat) -> str:
    """Turn a chat into the plain text the model reads: header, then one line per message."""
    lines = [f"trade_date: {chat.trade_date}", f"our_trader: {chat.our_trader}", "chat:"]
    lines += [f"[{m.ts}] {m.speaker}: {m.text}" for m in chat.messages]
    return "\n".join(lines)


def mcp_client() -> MultiServerMCPClient:
    """MCP client for the reference-data server."""
    return stdio_client("desk-refdata", "mcp_server.server")


class TicketAgent(MCPAgent[TradeTicket]):
    """Reads a futures chat into a TradeTicket, using the reference-data tools to check its work."""

    server_name = "desk-refdata"
    system_prompt = SYSTEM_PROMPT
    response_format = TradeTicket

    def client(self) -> MultiServerMCPClient:
        """MCP client for the reference-data server."""
        return mcp_client()

    async def extract(self, chat: Chat) -> tuple[TradeTicket, dict[str, Any]]:
        """Extract one chat and fill in the counterparty code from reference data."""
        ticket, meta = await self.run(render_chat(chat))
        return enrich(ticket), meta


async def extract_many(
    chats: list[Chat], model: str = DEFAULT_MODEL, concurrency: int | None = None
) -> list[tuple[TradeTicket | None, dict[str, Any]]]:
    """All chats over one MCP session. Returns [(ticket or None, meta)]; failed items carry meta["error"]."""
    out = await run_many(TicketAgent(model), [render_chat(c) for c in chats], concurrency)
    return [((enrich(t) if t is not None else None), meta) for t, meta in out]

"""LangChain agent that reads a trader chat and returns a structured trade ticket.

The agent gets its tools from the MCP server (mcp_server/server.py) over stdio, so the
same tools work from Claude Desktop or any other MCP client. It returns a TradeTicket
through structured output; deterministic code (tradechat.validate) then decides the flags.

Model is set with TRADECHAT_MODEL, e.g. "anthropic:claude-sonnet-5-5" or "openai:gpt-5.1".
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain_mcp_adapters.client import MultiServerMCPClient

from .schema import Chat, TradeTicket

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = os.environ.get("TRADECHAT_MODEL", "anthropic:claude-sonnet-5-5")

SYSTEM_PROMPT = """You are a middle-office assistant on a commodities trading desk. You read an
instant-message chat between our trader and a counterparty trader and produce the trade
ticket that should be booked. Precision matters more than completeness: a ticket booked
for a trade that never happened is the worst possible error.

Conventions on this desk:
- Side is always from OUR desk's point of view (the "our_trader" handle).
- The quoting side (maker) shows a two-way price "bid/offer". "72.40/45" means bid 72.40, offer 72.45.
- The taker says "mine" / "lift" / "pay" to BUY at the offer, or "yours" / "hit" / "sell" to SELL at the bid.
  Work out who said it: if the counterparty says "mine", the counterparty buys and WE SELL.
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
- Use lookup_counterparty on the counterparty's handle. If it is not found, set counterparty
  to null; never invent a code. Still fill counterparty_trader with the handle.
- Ignore small talk, including any numbers in it.
- Report the price and size that were actually agreed, even if they look wrong. Then call
  check_ticket on your draft; its flags go to a human, you do not change the terms because of them.
"""


def render_chat(chat: Chat) -> str:
    lines = [f"trade_date: {chat.trade_date}", f"our_trader: {chat.our_trader}", "chat:"]
    lines += [f"[{m.ts}] {m.speaker}: {m.text}" for m in chat.messages]
    return "\n".join(lines)


def mcp_client() -> MultiServerMCPClient:
    return MultiServerMCPClient({
        "desk-refdata": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "mcp_server.server"],
            "cwd": str(ROOT),
            "env": {**os.environ, "PYTHONPATH": str(ROOT)},
        }
    })


class TicketAgent:
    """Holds the MCP tools and compiled agent so a batch of chats reuses them."""

    def __init__(self, model: str = DEFAULT_MODEL):
        self.model_name = model
        self._agent = None
        self._lock = asyncio.Lock()

    async def _ensure(self):
        async with self._lock:
            if self._agent is None:
                tools = await mcp_client().get_tools()
                llm = init_chat_model(self.model_name, temperature=0)
                self._agent = create_agent(
                    llm, tools, system_prompt=SYSTEM_PROMPT, response_format=TradeTicket
                )
        return self._agent

    async def extract(self, chat: Chat) -> tuple[TradeTicket, dict]:
        agent = await self._ensure()
        result = await agent.ainvoke({"messages": [{"role": "user", "content": render_chat(chat)}]})
        ticket: TradeTicket = result["structured_response"]
        tool_calls = [
            tc["name"] for m in result["messages"] for tc in (getattr(m, "tool_calls", None) or [])
        ]
        return ticket, {"tool_calls": tool_calls}


async def extract_many(chats: list[Chat], model: str = DEFAULT_MODEL, concurrency: int = 4):
    agent = TicketAgent(model)
    sem = asyncio.Semaphore(concurrency)

    async def one(c: Chat):
        async with sem:
            try:
                return await agent.extract(c)
            except Exception as e:  # one bad chat should not sink the eval run
                return None, {"error": f"{type(e).__name__}: {e}"}

    return await asyncio.gather(*(one(c) for c in chats))

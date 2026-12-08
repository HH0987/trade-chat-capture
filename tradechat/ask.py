"""Answer questions about the trade book with a LangChain agent over the desk-book MCP server.

python -m tradechat.ask "What's our net Brent position in March 27?"
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient
from pydantic import BaseModel, Field

from .mcp_agent import DEFAULT_MODEL, MCPAgent, run_many, stdio_client
from .store import DEFAULT_URL


class BookAnswer(BaseModel):
    answer: str = Field(description="One or two plain sentences answering the question")
    value: float | None = Field(
        default=None, description="The headline number, unrounded, if the question asks for one"
    )
    unit: str | None = Field(default=None, description="Unit of value, e.g. lots, USD, EUR, trades")


SYSTEM_PROMPT = """You answer questions from traders and middle office about today's trade book.
Every number must come from a tool result; never estimate or work numbers out from memory.
- Positions are in lots; positive is long. Spreads count as two legs (get_positions handles this).
- Unless the question says "confirmed", include trades still waiting for confirmation.
- Counterparties may be named in full ("Calder Commodities"); use list_counterparties to get the code.
- Products: BRENT, WTI, GASOIL, TTF, HH. Months are written like MAR27.
- If the tools return nothing for a filter, the answer is zero; say so.
- Give value as the exact number from the tool (no rounding), with its unit."""


def book_client(db_url: str = DEFAULT_URL) -> MultiServerMCPClient:
    return stdio_client("desk-book", "mcp_server.book_server", {"TRADECHAT_DB_URL": db_url})


class BookAgent(MCPAgent[BookAnswer]):
    server_name = "desk-book"
    system_prompt = SYSTEM_PROMPT
    response_format = BookAnswer

    def __init__(self, model: str = DEFAULT_MODEL, db_url: str = DEFAULT_URL):
        super().__init__(model)
        self.db_url = db_url

    def client(self) -> MultiServerMCPClient:
        return book_client(self.db_url)

    async def ask(self, question: str) -> tuple[BookAnswer, dict[str, Any]]:
        return await self.run(question)


async def ask_many(
    questions: list[str], model: str = DEFAULT_MODEL, db_url: str = DEFAULT_URL, concurrency: int | None = None
) -> list[tuple[BookAnswer | None, dict[str, Any]]]:
    return await run_many(BookAgent(model, db_url), questions, concurrency)


if __name__ == "__main__":
    a, meta = asyncio.run(BookAgent().ask(" ".join(sys.argv[1:])))
    print(a.model_dump_json(indent=2), "\n", meta)

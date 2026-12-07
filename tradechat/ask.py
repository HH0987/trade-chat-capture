"""Answer questions about the trade book with a LangChain agent over the desk-book MCP server.

    python -m tradechat.ask "What's our net Brent position in March 27?"
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Optional

from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain_mcp_adapters.client import MultiServerMCPClient
from pydantic import BaseModel, Field

from .agent import DEFAULT_MODEL, ROOT
from .store import DEFAULT_URL


class BookAnswer(BaseModel):
    answer: str = Field(description="One or two plain sentences answering the question")
    value: Optional[float] = Field(default=None, description="The headline number, unrounded, if the question asks for one")
    unit: Optional[str] = Field(default=None, description="Unit of value, e.g. lots, USD, EUR, trades")


SYSTEM_PROMPT = """You answer questions from traders and middle office about today's trade book.
Every number must come from a tool result; never estimate or work numbers out from memory.
- Positions are in lots; positive is long. Spreads count as two legs (get_positions handles this).
- Unless the question says "confirmed", include trades still waiting for confirmation.
- Counterparties may be named in full ("Calder Commodities"); use list_counterparties to get the code.
- Products: BRENT, WTI, GASOIL, TTF, HH. Months are written like MAR27.
- If the tools return nothing for a filter, the answer is zero; say so.
- Give value as the exact number from the tool (no rounding), with its unit."""


def book_client(db_url: str = DEFAULT_URL) -> MultiServerMCPClient:
    return MultiServerMCPClient({
        "desk-book": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "mcp_server.book_server"],
            "cwd": str(ROOT),
            "env": {**os.environ, "PYTHONPATH": str(ROOT), "TRADECHAT_DB_URL": db_url},
        }
    })


class BookAgent:
    def __init__(self, model: str = DEFAULT_MODEL, db_url: str = DEFAULT_URL):
        self.model_name, self.db_url = model, db_url
        self._agent, self._lock = None, asyncio.Lock()

    async def _ensure(self):
        async with self._lock:
            if self._agent is None:
                tools = await book_client(self.db_url).get_tools()
                llm = init_chat_model(self.model_name, temperature=0)
                self._agent = create_agent(llm, tools, system_prompt=SYSTEM_PROMPT, response_format=BookAnswer)
        return self._agent

    async def ask(self, question: str) -> tuple[BookAnswer, list[str]]:
        agent = await self._ensure()
        res = await agent.ainvoke({"messages": [{"role": "user", "content": question}]})
        calls = [tc["name"] for m in res["messages"] for tc in (getattr(m, "tool_calls", None) or [])]
        return res["structured_response"], calls


async def ask_many(questions: list[str], model: str = DEFAULT_MODEL, db_url: str = DEFAULT_URL, concurrency: int = 4):
    agent, sem = BookAgent(model, db_url), asyncio.Semaphore(concurrency)

    async def one(q):
        async with sem:
            try:
                return await agent.ask(q)
            except Exception as e:
                return None, [f"error: {type(e).__name__}: {e}"]

    return await asyncio.gather(*(one(q) for q in questions))


if __name__ == "__main__":
    a, calls = asyncio.run(BookAgent().ask(" ".join(sys.argv[1:])))
    print(a.model_dump_json(indent=2), "\ntools:", calls)

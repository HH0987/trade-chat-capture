"""Answer questions about the trade book with one agent and in-process, read-only tools.

python -m tradechat.ask "What's our net Brent position in March 27?"
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from pydantic import BaseModel, Field

from .book_tools import BookTools
from .llm import DEFAULT_MODEL, Reader, run_many
from .store import DEFAULT_URL


class BookAnswer(BaseModel):
    """The book agent's answer: a value with its unit, plus how it was worked out."""

    answer: str = Field(description="One or two plain sentences answering the question")
    value: float | None = Field(
        default=None, description="The headline number, unrounded, if the question asks for one"
    )
    unit: str | None = Field(default=None, description="Unit of value, e.g. lots, USD, EUR, trades")
    sources: list[str] = Field(
        default_factory=list, description="Ids of the chats or threads the answer relies on, if any"
    )


SYSTEM_PROMPT = """You answer questions from traders and middle office about today's trade book.
Every number must come from a tool result; never estimate or work numbers out from memory.
- Positions are in lots; positive is long. Spreads count as two legs (get_positions handles this).
- Unless the question says "confirmed", include trades still waiting for confirmation.
- Counterparties may be named in full ("Calder Commodities"); use list_counterparties to get the code.
- Products: BRENT, WTI, GASOIL, TTF, HH. Months are written like MAR27.
- If the tools return nothing for a filter, the answer is zero; say so.
- Give value as the exact number from the tool (no rounding), with its unit.
- For counts, use the count fields the tools return (count, count_by_state, ...). Never count
  rows yourself.
- Where a deal stands (agreed, still subject to a condition, not agreed, waiting for review,
  confirmed) is a fact in the book: use list_physical_deals and cite each deal's thread_id.
- To list ALL or EVERY conversation about a tagged topic (credit approval, vessel approval,
  laycan changes, no deal, port congestion, freight, demurrage), use list_by_topic: it is
  complete, search is not. Cite every conversation it returns and give its coverage
  ("checked 120 of 120").
- For other questions about what was said (reasons, who mentioned what), use
  search_documents, at most 3 times per question; answer only from the passages it returns and
  list their doc_ids in sources. If nothing relevant comes back, say so; don't guess."""


class BookAgent(Reader[BookAnswer]):
    """Answers questions about the book and its source conversations with read-only tools.

    The tools are plain functions in this process (tradechat.book_tools). Numbers come from
    fixed queries over the book; what was said comes from document search. The agent never
    writes SQL and can't change anything.
    """

    def __init__(self, model_name: str = DEFAULT_MODEL, db_url: str = DEFAULT_URL, model: Any = None):
        self.db_url = db_url
        super().__init__(SYSTEM_PROMPT, BookAnswer, model_name, model, tools=BookTools(db_url).tools())

    async def ask(self, question: str) -> tuple[BookAnswer, dict[str, Any]]:
        """Answer one question."""
        return await self.run(question)


async def ask_many(
    questions: list[str], model: str = DEFAULT_MODEL, db_url: str = DEFAULT_URL, concurrency: int | None = None
) -> list[tuple[BookAnswer | None, dict[str, Any]]]:
    """Answer a batch of questions."""
    return await run_many(BookAgent(model, db_url), questions, concurrency)


if __name__ == "__main__":
    a, meta = asyncio.run(BookAgent().ask(" ".join(sys.argv[1:])))
    print(a.model_dump_json(indent=2), "\n", meta)

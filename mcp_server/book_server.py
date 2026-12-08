"""MCP server for questions about the trade book. Read-only.

Tools are fixed, parameterised queries over the trade store (tradechat.book). The model
picks the tool and the filters; it never writes SQL, and nothing here can change a trade.

    TRADECHAT_DB_URL=postgresql+psycopg://... python -m mcp_server.book_server
"""

from __future__ import annotations

import argparse
from functools import lru_cache
from typing import Any

from mcp.server.fastmcp import FastMCP

from tradechat import book
from tradechat.documents import DocumentStore
from tradechat.store import DEFAULT_URL, TradeStore

mcp = FastMCP("desk-book")


@lru_cache(maxsize=1)
def store() -> TradeStore:
    """Open the book read-only: the database itself refuses writes from this server."""
    return TradeStore(DEFAULT_URL, read_only=True)


@mcp.tool()
def list_counterparties() -> dict[str, Any]:
    """All counterparties: code, legal name and credit status. Use it to turn a name into a code."""
    rows = book.list_counterparties()
    return {"count": len(rows), "counterparties": rows}


@mcp.tool()
def get_positions(
    product: str | None = None,
    tenor: str | None = None,
    counterparty: str | None = None,
    include_unconfirmed: bool = True,
) -> dict[str, Any]:
    """Net position in lots (positive = long) by product and month.

    Spreads are split into their two legs. product: BRENT, WTI, GASOIL, TTF or HH.
    tenor: a single month like MAR27. counterparty: a code like NGET (see list_counterparties).
    include_unconfirmed=False counts only trades a person has confirmed.
    """
    rows = book.positions(store(), product, tenor, counterparty, include_unconfirmed)
    return {"total_net_lots": sum(r["net_lots"] for r in rows), "by_month": rows}


@mcp.tool()
def list_trades(
    product: str | None = None,
    tenor: str | None = None,
    counterparty: str | None = None,
    side: str | None = None,
    state: str | None = None,
) -> dict[str, Any]:
    """Trades in the book.

    side: buy or sell (our side). state: inferred (waiting for a person
    to confirm), confirmed, rejected or cancelled; default is inferred and confirmed together.
    tenor matches either leg of a spread.
    """
    rows = book.list_trades(store(), product, tenor, counterparty, side, state)
    return {"count": len(rows), "total_lots": sum(r["volume_lots"] or 0 for r in rows), "trades": rows}


@mcp.tool()
def get_mark_to_market(
    product: str | None = None, counterparty: str | None = None, include_unconfirmed: bool = True
) -> dict[str, Any]:
    """P&L of live trades against today's curve, split by currency (USD or EUR)."""
    return book.mark_to_market(store(), product, counterparty, include_unconfirmed)


@mcp.tool()
def get_curve_shift_pnl(product: str, shift: float, include_unconfirmed: bool = True) -> dict[str, Any]:
    """P&L change if the whole curve for one product moves by `shift` in its price unit.

    E.g. 1.0 = one dollar per barrel for BRENT). Spreads are unaffected by a parallel move.
    """
    return book.curve_shift_pnl(store(), product, shift, include_unconfirmed)


@mcp.tool()
def reconcile_with_exchange() -> dict[str, Any]:
    """Match the book against exchange clearing confirms and list the breaks."""
    return book.reconcile(store())


@mcp.tool()
def get_trade_history(trade_id: str) -> dict[str, Any]:
    """Every event on a trade: captured, amended, cancelled, confirmed, rejected; who and when."""
    return {"trade_id": trade_id, "events": store().history(trade_id)}


@mcp.tool()
def search_documents(
    query: str, k: int = 5, kind: str | None = None, counterparty: str | None = None
) -> dict[str, Any]:
    """Search the original chats and negotiation threads by meaning and by exact words.

    Use for questions about what was said: reasons, topics, who mentioned what, how a deal
    went. Not for numbers; positions and P&L come from the other tools. kind: futures_chat or
    physical_thread. counterparty: code from list_counterparties. Each result has the
    document id, the best-matching passage, and the trade or deal booked from it (if any).
    """
    docs = DocumentStore(store())
    try:
        results = docs.search(query, k, kind, counterparty)
        note = None
    except RuntimeError as e:  # embedding model unavailable: fall back to exact words
        results = docs.search(query, k, kind, counterparty, mode="words")
        note = f"meaning search unavailable ({e}); matched exact words only"
    return {"count": len(results), "results": results, "note": note}


def main() -> None:
    """Serve the read-only book tools over stdio."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    mcp.run(transport=ap.parse_args().transport)


if __name__ == "__main__":
    main()

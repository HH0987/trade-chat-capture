"""MCP server for questions about the trade book. Read-only.

Tools are fixed, parameterised queries over the trade store (tradechat.book). The model
picks the tool and the filters; it never writes SQL, and nothing here can change a trade.

    TRADECHAT_DB_URL=postgresql+psycopg://... python -m mcp_server.book_server
"""

from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache
from typing import Any

from mcp.server.fastmcp import FastMCP

from tradechat import book
from tradechat.documents import DocumentStore
from tradechat.physical.store import PhysicalStore
from tradechat.store import DEFAULT_URL, TradeStore
from tradechat.tagging import TOPICS, TagStore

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
    by_state = dict(Counter(r["state"] for r in rows))
    return {
        "count": len(rows),
        "count_by_state": by_state,  # so nobody has to count rows by hand
        "total_lots": sum(r["volume_lots"] or 0 for r in rows),
        "trades": rows,
    }


@mcp.tool()
def list_physical_deals(
    state: str | None = None,
    deal_status: str | None = None,
    counterparty: str | None = None,
    grade: str | None = None,
) -> dict[str, Any]:
    """Physical cargo deals in the book, with counts. Use for any question about a deal's status.

    deal_status: agreed, subject (agreed but a condition such as credit or vessel approval is
    still open) or not_agreed. state: inferred (waiting for review), confirmed or rejected.
    counterparty: code from list_counterparties. Each deal has its thread_id, the id of the
    conversation it came from, for citing as a source.
    """
    deals = []
    for d in PhysicalStore(store()).deals(state):
        if deal_status and d["deal_status"] != deal_status:
            continue
        if counterparty and d["counterparty"] != counterparty.upper():
            continue
        if grade and d["grade"] != grade.upper():
            continue
        t = d["terms"] or {}
        deals.append(
            {
                "deal_id": d["deal_id"],
                "thread_id": d["thread_id"],
                "state": d["state"],
                "deal_status": d["deal_status"],
                "grade": d["grade"],
                "counterparty": d["counterparty"],
                "side": t.get("side"),
                "quantity": t.get("quantity"),
                "quantity_unit": t.get("quantity_unit"),
                "incoterm": t.get("incoterm"),
                "laycan_start": t.get("laycan_start"),
            }
        )
    return {
        "count": len(deals),
        "count_by_deal_status": dict(Counter(d["deal_status"] for d in deals)),
        "count_by_state": dict(Counter(d["state"] for d in deals)),
        "deals": deals,
    }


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


@mcp.tool()
def list_by_topic(topic: str, counterparty: str | None = None) -> dict[str, Any]:
    """Every physical negotiation tagged with a topic, each with the line that shows it.

    Use when asked to list ALL or EVERY conversation about one of these topics; unlike
    search, it is complete. Topics: credit_approval, vessel_approval, laycan_change, no_deal,
    port_congestion, freight, demurrage. counterparty: code from list_counterparties.
    The coverage field says how many conversations were checked; say so in the answer, and
    if it is not complete, say the list may be missing some.
    """
    if topic not in TOPICS:
        return {"error": f"unknown topic {topic!r}", "topics": TOPICS}
    return TagStore(store()).by_topic(topic, counterparty)


def main() -> None:
    """Serve the read-only book tools over stdio."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    mcp.run(transport=ap.parse_args().transport)


if __name__ == "__main__":
    main()

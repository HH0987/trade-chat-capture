"""The read-only questions the book can answer, as plain functions with typed arguments.

The Q&A agent calls these in-process as its tools. The MCP book server publishes the same
functions to outside clients such as Claude Desktop. Each is a fixed, parameterised query over
the trade store (tradechat.book): the model picks the tool and the filters, never writes SQL,
and the store is opened read-only, so nothing here can change a trade.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from functools import cached_property
from typing import Any

from . import book
from .documents import DocumentStore
from .physical.store import PhysicalStore
from .store import DEFAULT_URL, TradeStore
from .tagging import TOPICS, TagStore


class BookTools:
    """The book's read-only tools, bound to one database."""

    def __init__(self, db_url: str = DEFAULT_URL, store: TradeStore | None = None):
        self.db_url = db_url
        if store is not None:
            self.__dict__["store"] = store

    @cached_property
    def store(self) -> TradeStore:
        """Open the book read-only: the database itself refuses writes from these tools."""
        return TradeStore(self.db_url, read_only=True)

    def tools(self) -> list[Callable[..., dict[str, Any]]]:
        """Every tool, in the order the model sees them."""
        return [
            self.list_counterparties,
            self.get_positions,
            self.list_trades,
            self.list_physical_deals,
            self.get_mark_to_market,
            self.get_curve_shift_pnl,
            self.reconcile_with_exchange,
            self.get_trade_history,
            self.search_documents,
            self.list_by_topic,
        ]

    def list_counterparties(self) -> dict[str, Any]:
        """All counterparties: code, legal name and credit status. Use it to turn a name into a code."""
        rows = book.list_counterparties()
        return {"count": len(rows), "counterparties": rows}

    def get_positions(
        self,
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
        rows = book.positions(self.store, product, tenor, counterparty, include_unconfirmed)
        return {"total_net_lots": sum(r["net_lots"] for r in rows), "by_month": rows}

    def list_trades(
        self,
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
        rows = book.list_trades(self.store, product, tenor, counterparty, side, state)
        by_state = dict(Counter(r["state"] for r in rows))
        return {
            "count": len(rows),
            "count_by_state": by_state,  # so nobody has to count rows by hand
            "total_lots": sum(r["volume_lots"] or 0 for r in rows),
            "trades": rows,
        }

    def list_physical_deals(
        self,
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
        for d in PhysicalStore(self.store).deals(state):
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

    def get_mark_to_market(
        self, product: str | None = None, counterparty: str | None = None, include_unconfirmed: bool = True
    ) -> dict[str, Any]:
        """P&L of live trades against today's curve, split by currency (USD or EUR)."""
        return book.mark_to_market(self.store, product, counterparty, include_unconfirmed)

    def get_curve_shift_pnl(self, product: str, shift: float, include_unconfirmed: bool = True) -> dict[str, Any]:
        """P&L change if the whole curve for one product moves by `shift` in its price unit.

        E.g. 1.0 = one dollar per barrel for BRENT). Spreads are unaffected by a parallel move.
        """
        return book.curve_shift_pnl(self.store, product, shift, include_unconfirmed)

    def reconcile_with_exchange(self) -> dict[str, Any]:
        """Match the book against exchange clearing confirms and list the breaks."""
        return book.reconcile(self.store)

    def get_trade_history(self, trade_id: str) -> dict[str, Any]:
        """Every event on a trade: captured, amended, cancelled, confirmed, rejected; who and when."""
        return {"trade_id": trade_id, "events": self.store.history(trade_id)}

    def search_documents(
        self, query: str, k: int = 5, kind: str | None = None, counterparty: str | None = None
    ) -> dict[str, Any]:
        """Search the original chats and negotiation threads by meaning and by exact words.

        Use for questions about what was said: reasons, topics, who mentioned what, how a deal
        went. Not for numbers; positions and P&L come from the other tools. kind: futures_chat or
        physical_thread. counterparty: code from list_counterparties. Each result has the
        document id, the best-matching passage, and the trade or deal booked from it (if any).
        """
        docs = DocumentStore(self.store)
        try:
            results = docs.search(query, k, kind, counterparty)
            note = None
        except RuntimeError as e:  # embedding model unavailable: fall back to exact words
            results = docs.search(query, k, kind, counterparty, mode="words")
            note = f"meaning search unavailable ({e}); matched exact words only"
        return {"count": len(results), "results": results, "note": note}

    def list_by_topic(self, topic: str, counterparty: str | None = None) -> dict[str, Any]:
        """Every physical negotiation tagged with a topic, each with the line that shows it.

        Use when asked to list ALL or EVERY conversation about one of these topics; unlike
        search, it is complete. Topics: credit_approval, vessel_approval, laycan_change, no_deal,
        port_congestion, freight, demurrage. counterparty: code from list_counterparties.
        The coverage field says how many conversations were checked; say so in the answer, and
        if it is not complete, say the list may be missing some.
        """
        if topic not in TOPICS:
            return {"error": f"unknown topic {topic!r}", "topics": TOPICS}
        return TagStore(self.store).by_topic(topic, counterparty)

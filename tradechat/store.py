"""Trade store: current trades plus an append-only event history.

Every change to a trade (captured by the agent, amended by a later read of the chat,
cancelled, confirmed or rejected by a person) is written as an event, and the `trades`
row is updated in the same transaction. `trades` answers "what is the book now";
`trade_events` answers "who changed what, and when".

Lifecycle:  inferred --confirm--> confirmed
            inferred --reject---> rejected
            any      --cancel---> cancelled
            confirmed --amend---> inferred (a changed trade needs confirming again)

Controls:
- Optimistic locking: every write is `UPDATE ... WHERE version = <the version read>`, and a
  confirm must name the version the person looked at. If the trade changed in between, the
  write is refused with ConflictError rather than confirming terms nobody reviewed.
- Segregation of duties: the trader on the chat cannot confirm or reject their own trade.
- Read-only mode (TradeStore(read_only=True)) for anything that only answers questions; the
  database itself refuses writes on those connections.

Works on Postgres (TRADECHAT_DB_URL=postgresql+psycopg://...) and on SQLite for local use.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.pool import NullPool

from .refdata import FORWARD_CURVES, TRADE_DATE
from .schema import TERM_FIELDS, Status, TradeTicket
from .settings import settings

DEFAULT_URL = settings().db_url

meta = sa.MetaData()

trades = sa.Table(
    "trades",
    meta,
    sa.Column("trade_id", sa.String(40), primary_key=True),
    sa.Column("chat_id", sa.String(40), nullable=False, unique=True),
    sa.Column("trade_date", sa.String(10), nullable=False),
    sa.Column("our_trader", sa.String(40), nullable=False),
    sa.Column("state", sa.String(12), nullable=False),  # inferred | confirmed | rejected | cancelled
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("side", sa.String(4)),
    sa.Column("product", sa.String(10)),
    sa.Column("structure", sa.String(10)),
    sa.Column("tenor", sa.String(11)),
    sa.Column("volume_lots", sa.Float),
    sa.Column("price", sa.Float),
    sa.Column("counterparty_trader", sa.String(40)),
    sa.Column("counterparty", sa.String(10)),
    sa.Column("flags", sa.JSON, nullable=False, default=list),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("state in ('inferred','confirmed','rejected','cancelled')", name="ck_state"),
    sa.CheckConstraint("volume_lots is null or volume_lots > 0", name="ck_volume"),
)

trade_events = sa.Table(
    "trade_events",
    meta,
    sa.Column("event_id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("trade_id", sa.String(40), sa.ForeignKey("trades.trade_id"), nullable=False, index=True),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("event_type", sa.String(12), nullable=False),  # CAPTURED AMENDED CANCELLED CONFIRMED REJECTED
    sa.Column("actor", sa.String(40), nullable=False),
    sa.Column("note", sa.String(200)),
    sa.Column("snapshot", sa.JSON, nullable=False),
    sa.Column("at", sa.DateTime(timezone=True), nullable=False),
)

clearing_confirms = sa.Table(
    "clearing_confirms",
    meta,
    sa.Column("confirm_id", sa.String(40), primary_key=True),
    sa.Column("trade_date", sa.String(10), nullable=False),
    sa.Column("side", sa.String(4), nullable=False),
    sa.Column("product", sa.String(10), nullable=False),
    sa.Column("tenor", sa.String(11), nullable=False),
    sa.Column("volume_lots", sa.Float, nullable=False),
    sa.Column("price", sa.Float, nullable=False),
)

market_curves = sa.Table(
    "market_curves",
    meta,
    sa.Column("as_of", sa.String(10), primary_key=True),
    sa.Column("product", sa.String(10), primary_key=True),
    sa.Column("tenor", sa.String(5), primary_key=True),
    sa.Column("price", sa.Float, nullable=False),
)


class ConflictError(ValueError):
    """The trade changed since it was read; re-read and try again."""


class SegregationError(PermissionError):
    """The person who did the trade cannot approve it."""


def _now() -> datetime:
    return datetime.now(UTC)


def _terms(t: TradeTicket) -> dict[str, Any]:
    d = t.model_dump(mode="json")
    return {f: d[f] for f in TERM_FIELDS}


class TradeStore:
    """The futures book: trades, their event history, clearing confirms and market curves."""

    def __init__(self, url: str = DEFAULT_URL, read_only: bool = False):
        # Lambda freezes between invocations, so pooled connections go stale: don't pool there.
        # Put RDS Proxy in front of Postgres to do the pooling instead.
        kw = {"poolclass": NullPool} if os.environ.get("AWS_LAMBDA_FUNCTION_NAME") else {}
        self.engine = sa.create_engine(url, future=True, **kw)
        self.read_only = read_only
        if read_only:
            dialect = self.engine.dialect.name

            @sa.event.listens_for(self.engine, "connect")
            def _ro(dbapi_conn: Any, _: Any) -> None:
                cur = dbapi_conn.cursor()
                if dialect == "postgresql":
                    cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
                    dbapi_conn.commit()
                elif dialect == "sqlite":
                    cur.execute("PRAGMA query_only = ON")
                cur.close()

    # ---- setup ----
    @staticmethod
    def _register_all_tables() -> None:
        # Tables are defined next to the code that uses them. Load every module so reset and
        # create see the whole schema, whichever parts this process happened to import.
        import importlib

        for module in ("documents", "tagging", "jobs", "physical.store"):
            importlib.import_module(f"tradechat.{module}")

    def _extensions(self) -> None:
        # Document search stores vectors with pgvector; only needed once its tables are registered.
        if self.engine.dialect.name == "postgresql" and "document_chunks" in meta.tables:
            with self.engine.begin() as cx:
                cx.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))

    def reset(self) -> None:
        """Drop and recreate all tables and load today's curves. For evals and tests only."""
        self._register_all_tables()
        self._extensions()
        meta.drop_all(self.engine)
        meta.create_all(self.engine)
        with self.engine.begin() as cx:
            cx.execute(
                market_curves.insert(),
                [
                    {"as_of": TRADE_DATE, "product": p, "tenor": t, "price": px}
                    for p, curve in FORWARD_CURVES.items()
                    for t, px in curve.items()
                ],
            )

    def create(self) -> None:
        """Create any missing tables. Production uses migrations instead."""
        self._register_all_tables()
        self._extensions()
        meta.create_all(self.engine)

    # ---- writes ----
    def _event(
        self,
        cx: sa.Connection,
        trade_id: str,
        version: int,
        kind: str,
        actor: str,
        snapshot: dict[str, Any],
        note: str | None = None,
    ) -> None:
        cx.execute(
            trade_events.insert().values(
                trade_id=trade_id,
                version=version,
                event_type=kind,
                actor=actor,
                note=note,
                snapshot=snapshot,
                at=_now(),
            )
        )

    def _update(self, cx: sa.Connection, row: sa.RowMapping, **values: Any) -> int:
        """Bump the version, guarded by the version we read. Raises ConflictError if it moved."""
        v: int = row["version"] + 1
        res = cx.execute(
            trades.update()
            .where(trades.c.trade_id == row["trade_id"], trades.c.version == row["version"])
            .values(version=v, updated_at=_now(), **values)
        )
        if res.rowcount != 1:
            raise ConflictError(f"{row['trade_id']} changed since version {row['version']}")
        return v

    def record_capture(
        self,
        chat_id: str,
        trade_date: str,
        our_trader: str,
        ticket: TradeTicket,
        flags: list[dict[str, Any]],
        actor: str,
    ) -> str | None:
        """Write what the extractor read from a chat. Re-reading the same chat updates the trade.

        Returns the trade_id, or None for a chat with nothing to book.
        """
        trade_id = f"T-{chat_id}"
        terms = _terms(ticket)
        flag_list = [{"flag": f["flag"], "detail": f.get("detail")} for f in flags]  # kept for the reviewer
        with self.engine.begin() as cx:
            row = cx.execute(sa.select(trades).where(trades.c.chat_id == chat_id)).mappings().first()
            if row is None:
                if ticket.status == Status.DISCUSSED:
                    return None
                state = "inferred" if ticket.status == Status.DONE else "cancelled"
                cx.execute(
                    trades.insert().values(
                        trade_id=trade_id,
                        chat_id=chat_id,
                        trade_date=trade_date,
                        our_trader=our_trader,
                        state=state,
                        version=1,
                        flags=flag_list,
                        updated_at=_now(),
                        **terms,
                    )
                )
                self._event(
                    cx,
                    trade_id,
                    1,
                    "CAPTURED" if state == "inferred" else "CANCELLED",
                    actor,
                    {**terms, "flags": flag_list},
                )
                return trade_id

            if ticket.status != Status.DONE:
                if row["state"] != "cancelled":
                    v = self._update(cx, row, state="cancelled")
                    self._event(cx, row["trade_id"], v, "CANCELLED", actor, {f: row[f] for f in TERM_FIELDS})
                return str(row["trade_id"])

            if {f: row[f] for f in TERM_FIELDS} != terms or row["state"] == "cancelled":
                v = self._update(cx, row, state="inferred", flags=flag_list, **terms)
                self._event(cx, row["trade_id"], v, "AMENDED", actor, {**terms, "flags": flag_list})
            return str(row["trade_id"])

    def _transition(
        self,
        trade_id: str,
        frm: set[str],
        to: str,
        kind: str,
        user: str,
        seen_version: int | None,
        note: str | None = None,
    ) -> int:
        with self.engine.begin() as cx:
            row = cx.execute(sa.select(trades).where(trades.c.trade_id == trade_id)).mappings().first()
            if row is None:
                raise KeyError(trade_id)
            if user == row["our_trader"]:
                raise SegregationError(f"{user} did this trade and cannot {kind.lower()} it")
            if seen_version is not None and seen_version != row["version"]:
                raise ConflictError(f"{trade_id} is at version {row['version']}, you reviewed {seen_version}")
            if row["state"] not in frm:
                raise ValueError(f"{trade_id} is {row['state']}; cannot {kind.lower()}")
            v = self._update(cx, row, state=to)
            self._event(cx, trade_id, v, kind, user, {f: row[f] for f in TERM_FIELDS}, note)
            return v

    def confirm(self, trade_id: str, user: str, seen_version: int | None = None) -> int:
        """Approve a ticket. Pass the version the person reviewed; the API always does."""
        return self._transition(trade_id, {"inferred"}, "confirmed", "CONFIRMED", user, seen_version)

    def reject(self, trade_id: str, user: str, reason: str, seen_version: int | None = None) -> int:
        """Reject a trade with a reason, under the same rules as confirming."""
        return self._transition(trade_id, {"inferred"}, "rejected", "REJECTED", user, seen_version, reason)

    def load_confirms(self, rows: list[dict[str, Any]]) -> None:
        """Replace the clearing confirms with the given rows."""
        with self.engine.begin() as cx:
            cx.execute(clearing_confirms.delete())
            if rows:
                cx.execute(clearing_confirms.insert(), rows)

    # ---- reads ----
    def trades(self, states: tuple[str, ...] = ("inferred", "confirmed")) -> list[dict[str, Any]]:
        """Trades in the given states."""
        with self.engine.connect() as cx:
            q = sa.select(trades).where(trades.c.state.in_(states)).order_by(trades.c.trade_id)
            return [dict(r) for r in cx.execute(q).mappings()]

    def get(self, trade_id: str) -> dict[str, Any] | None:
        """One trade in any state, or None."""
        with self.engine.connect() as cx:
            row = cx.execute(sa.select(trades).where(trades.c.trade_id == trade_id)).mappings().first()
        if row is None:
            return None
        return {**dict(row), "updated_at": row["updated_at"].isoformat()}

    def history(self, trade_id: str) -> list[dict[str, Any]]:
        """Every event on a trade in order."""
        with self.engine.connect() as cx:
            q = sa.select(trade_events).where(trade_events.c.trade_id == trade_id).order_by(trade_events.c.event_id)
            return [{**dict(r), "at": r["at"].isoformat()} for r in cx.execute(q).mappings()]

    def confirms(self) -> list[dict[str, Any]]:
        """All clearing confirms."""
        with self.engine.connect() as cx:
            q = sa.select(clearing_confirms).order_by(clearing_confirms.c.confirm_id)
            return [dict(r) for r in cx.execute(q).mappings()]

"""Physical deal store: same controls as the futures book.

- Every change is an event (CAPTURED, AMENDED, CANCELLED, CONFIRMED, REJECTED, AUTO_CONFIRMED).
- Optimistic locking: a confirm must name the version the person reviewed.
- Segregation of duties: the trader on the thread can't confirm or reject their own deal.
- A deal still "subject" to an open condition can't be confirmed.
- Auto-confirmation is a policy (TRADECHAT_AUTO_CONFIRM_TWO_SOURCE), off by default; when on,
  only deals that passed the two-source check are confirmed, and the event says so.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from ..store import ConflictError, SegregationError, TradeStore, _now, meta
from .schema import DealStatus, PhysicalExtraction

physical_deals = sa.Table(
    "physical_deals",
    meta,
    sa.Column("deal_id", sa.String(40), primary_key=True),
    sa.Column("thread_id", sa.String(60), nullable=False, unique=True),
    sa.Column("trade_date", sa.String(10), nullable=False),
    sa.Column("our_trader", sa.String(40), nullable=False),
    sa.Column("state", sa.String(12), nullable=False),  # inferred | confirmed | rejected | cancelled
    sa.Column("deal_status", sa.String(12), nullable=False),  # agreed | subject
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("grade", sa.String(30)),
    sa.Column("counterparty", sa.String(10)),
    sa.Column("terms", sa.JSON, nullable=False),
    sa.Column("evidence", sa.JSON, nullable=False),
    sa.Column("flags", sa.JSON, nullable=False),
    sa.Column("auto_book_eligible", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("state in ('inferred','confirmed','rejected','cancelled')", name="ck_physical_state"),
    sa.CheckConstraint("deal_status in ('agreed','subject')", name="ck_physical_deal_status"),
)

physical_deal_events = sa.Table(
    "physical_deal_events",
    meta,
    sa.Column("event_id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("deal_id", sa.String(40), sa.ForeignKey("physical_deals.deal_id"), nullable=False, index=True),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("event_type", sa.String(16), nullable=False),
    sa.Column("actor", sa.String(80), nullable=False),
    sa.Column("note", sa.String(300)),
    sa.Column("snapshot", sa.JSON, nullable=False),
    sa.Column("at", sa.DateTime(timezone=True), nullable=False),
)


class PhysicalStore:
    """Physical deals and their event history, with the same review controls as the futures book."""

    def __init__(self, store: TradeStore):
        self.engine = store.engine

    def _event(
        self,
        cx: sa.Connection,
        deal_id: str,
        version: int,
        kind: str,
        actor: str,
        snapshot: dict[str, Any],
        note: str | None = None,
    ) -> None:
        cx.execute(
            physical_deal_events.insert().values(
                deal_id=deal_id,
                version=version,
                event_type=kind,
                actor=actor,
                note=note,
                snapshot=snapshot,
                at=_now(),
            )
        )

    def _update(self, cx: sa.Connection, row: sa.RowMapping, **values: Any) -> int:
        v: int = row["version"] + 1
        res = cx.execute(
            physical_deals.update()
            .where(physical_deals.c.deal_id == row["deal_id"], physical_deals.c.version == row["version"])
            .values(version=v, updated_at=_now(), **values)
        )
        if res.rowcount != 1:
            raise ConflictError(f"{row['deal_id']} changed since version {row['version']}")
        return v

    def record(
        self,
        thread_id: str,
        trade_date: str,
        our_trader: str,
        x: PhysicalExtraction,
        flags: list[str] | list[dict[str, Any]],
        auto_book_eligible: bool,
        actor: str,
        auto_confirm: bool = False,
    ) -> str | None:
        """Write what was read from a thread. Re-reading the same thread updates the deal."""
        deal_id = f"P-{thread_id}"
        d = x.deal
        terms = d.model_dump(mode="json")
        evidence = [e.model_dump() for e in x.evidence]
        with self.engine.begin() as cx:
            row = (
                cx.execute(sa.select(physical_deals).where(physical_deals.c.thread_id == thread_id)).mappings().first()
            )
            if d.status == DealStatus.NOT_AGREED:
                if row is not None and row["state"] != "cancelled":
                    v = self._update(cx, row, state="cancelled")
                    self._event(cx, row["deal_id"], v, "CANCELLED", actor, terms, "no longer agreed on re-read")
                return row["deal_id"] if row else None
            values = dict(
                deal_status=d.status.value,
                grade=d.grade,
                counterparty=d.counterparty,
                terms=terms,
                evidence=evidence,
                flags=flags,
                auto_book_eligible=auto_book_eligible,
            )
            if row is None:
                cx.execute(
                    physical_deals.insert().values(
                        deal_id=deal_id,
                        thread_id=thread_id,
                        trade_date=trade_date,
                        our_trader=our_trader,
                        state="inferred",
                        version=1,
                        updated_at=_now(),
                        **values,
                    )
                )
                self._event(cx, deal_id, 1, "CAPTURED", actor, {**terms, "flags": flags})
                version = 1
            elif row["terms"] != terms or row["deal_status"] != d.status.value or row["state"] == "cancelled":
                version = self._update(cx, row, state="inferred", **values)
                self._event(cx, deal_id, version, "AMENDED", actor, {**terms, "flags": flags})
            else:
                return deal_id
            if auto_confirm and auto_book_eligible and d.status == DealStatus.AGREED:
                row = cx.execute(sa.select(physical_deals).where(physical_deals.c.deal_id == deal_id)).mappings().one()
                v = self._update(cx, row, state="confirmed")
                self._event(
                    cx, deal_id, v, "AUTO_CONFIRMED", "policy:two-source", terms, "chat and recap agree; no flags"
                )
        return deal_id

    def _transition(
        self,
        deal_id: str,
        frm: set[str],
        to: str,
        kind: str,
        user: str,
        seen_version: int | None,
        note: str | None = None,
    ) -> int:
        with self.engine.begin() as cx:
            row = cx.execute(sa.select(physical_deals).where(physical_deals.c.deal_id == deal_id)).mappings().first()
            if row is None:
                raise KeyError(deal_id)
            if user == row["our_trader"]:
                raise SegregationError(f"{user} did this deal and cannot {kind.lower()} it")
            if seen_version != row["version"]:
                raise ConflictError(f"{deal_id} is at version {row['version']}, you reviewed {seen_version}")
            if row["state"] not in frm:
                raise ValueError(f"{deal_id} is {row['state']}; cannot {kind.lower()}")
            if kind == "CONFIRMED" and row["deal_status"] == "subject":
                raise ValueError(f"{deal_id} is still subject to an open condition; cannot confirm")
            v = self._update(cx, row, state=to)
            self._event(cx, deal_id, v, kind, user, row["terms"], note)
            return v

    def confirm(self, deal_id: str, user: str, seen_version: int) -> int:
        """Confirm a deal. Not by the trader who did it, not while subject, and only at the version reviewed."""
        return self._transition(deal_id, {"inferred"}, "confirmed", "CONFIRMED", user, seen_version)

    def reject(self, deal_id: str, user: str, reason: str, seen_version: int) -> int:
        """Reject a deal with a reason, under the same rules as confirming."""
        return self._transition(deal_id, {"inferred"}, "rejected", "REJECTED", user, seen_version, reason)

    def deals(self, state: str | None = None) -> list[dict[str, Any]]:
        """All deals, optionally filtered by state."""
        q = sa.select(physical_deals).order_by(physical_deals.c.deal_id)
        if state:
            q = q.where(physical_deals.c.state == state)
        with self.engine.connect() as cx:
            return [{**dict(r), "updated_at": r["updated_at"].isoformat()} for r in cx.execute(q).mappings()]

    def get(self, deal_id: str) -> dict[str, Any] | None:
        """One deal, or None."""
        with self.engine.connect() as cx:
            r = cx.execute(sa.select(physical_deals).where(physical_deals.c.deal_id == deal_id)).mappings().first()
            return {**dict(r), "updated_at": r["updated_at"].isoformat()} if r else None

    def history(self, deal_id: str) -> list[dict[str, Any]]:
        """Every event on a deal in order."""
        q = (
            sa.select(physical_deal_events)
            .where(physical_deal_events.c.deal_id == deal_id)
            .order_by(physical_deal_events.c.event_id)
        )
        with self.engine.connect() as cx:
            return [{**dict(r), "at": r["at"].isoformat()} for r in cx.execute(q).mappings()]

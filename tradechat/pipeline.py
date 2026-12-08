"""End-to-end run: chats -> extractor -> trade store -> trader review -> clearing reconciliation.

    python -m tradechat.pipeline --engine truth      # book built from the correct tickets
    python -m tradechat.pipeline --engine baseline   # rule-based extractor
    python -m tradechat.pipeline --engine agent      # LLM agent (needs a model API key)

Trader review is simulated: tickets with no flags are confirmed, flagged ones stay "inferred"
for a person to look at. The report shows whether reconciliation found the breaks injected
into the exchange confirms, and how many extraction errors it brought to light.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .book import reconcile
from .confirms import generate_confirms
from .schema import TERM_FIELDS, Chat, Status, TradeTicket
from .store import DEFAULT_URL, TradeStore
from .validate import validate

ROOT = Path(__file__).resolve().parent.parent


def extract_all(engine: str, rows: list[dict[str, Any]], model: str | None = None) -> list[TradeTicket | None]:
    """Extract every chat with the chosen engine: truth, baseline or agent."""
    chats = [Chat.model_validate(r["chat"]) for r in rows]
    if engine == "truth":
        return [TradeTicket.model_validate(r["truth"]) for r in rows]
    if engine == "baseline":
        from .baseline import extract

        return [extract(c) for c in chats]
    import asyncio

    from .agent import DEFAULT_MODEL, extract_many

    return [t for t, _ in asyncio.run(extract_many(chats, model=model or DEFAULT_MODEL))]


def actor_for(engine: str, model: str | None) -> str:
    """Name recorded as the author of tickets from this engine."""
    if engine == "agent":
        from .agent import DEFAULT_MODEL

        return f"agent:{model or DEFAULT_MODEL}"
    return engine


def build_book(
    store: TradeStore, rows: list[dict[str, Any]], tickets: list[TradeTicket | None], actor: str
) -> dict[str, Any]:
    """Book the extracted tickets, auto-confirming clean ones, and count what was captured."""
    store.reset()
    captured = confirmed = left = 0
    for row, t in zip(rows, tickets):
        if t is None:
            continue
        flags = validate(t)
        c = row["chat"]
        tid = store.record_capture(c["chat_id"], c["trade_date"], c["our_trader"], t, flags, actor)
        if tid and t.status == Status.DONE:
            captured += 1
            if flags:
                left += 1
            else:
                store.confirm(tid, "middle-office-auto")
                confirmed += 1
    return {"captured": captured, "auto_confirmed_clean": confirmed, "flagged_for_review": left}


def score_recon(
    rows: list[dict[str, Any]],
    tickets: list[TradeTicket | None],
    recon: dict[str, Any],
    injected: list[dict[str, Any]],
    store_ref: TradeStore | None = None,
) -> dict[str, Any]:
    """Score reconciliation: which injected breaks were found, and how many wrong bookings it caught."""

    def ident(b: dict[str, Any]) -> tuple[str, str | None]:
        return (b["type"], b.get("trade_id") or b.get("confirm_id"))

    found = {ident(b) for b in recon["breaks"]}
    want = {ident(b) for b in injected}

    wrong = set()  # chat ids where the booked ticket differs from the truth
    for row, t in zip(rows, tickets):
        truth = TradeTicket.model_validate(row["truth"])
        t = t or TradeTicket(status=Status.DISCUSSED)
        booked, real = t.status == Status.DONE, truth.status == Status.DONE
        if booked != real or (booked and any(getattr(t, f) != getattr(truth, f) for f in TERM_FIELDS)):
            wrong.add(row["chat"]["chat_id"])
    touched = {(b.get("trade_id") or b.get("confirm_id")).split("-", 1)[1] for b in recon["breaks"]}
    surfaced = wrong & touched
    confirmed_ids = {r["chat_id"] for r in store_ref.trades(("confirmed",))} if store_ref else set()
    # Extraction errors that only affect fields the exchange doesn't see (counterparty).
    cp_only = {
        cid
        for cid in wrong - surfaced
        if (
            lambda r, t: (
                t is not None
                and t.status == Status.DONE
                and all(
                    getattr(t, f) == getattr(TradeTicket.model_validate(r["truth"]), f)
                    for f in TERM_FIELDS
                    if f not in ("counterparty_trader", "counterparty")
                )
            )
        )(
            next(r for r in rows if r["chat"]["chat_id"] == cid),
            tickets[[r["chat"]["chat_id"] for r in rows].index(cid)],
        )
    }
    return {
        "injected_breaks": len(want),
        "injected_breaks_found": len(want & found),
        "other_breaks": len(found - want),
        "tickets_wrong": len(wrong),
        "wrong_tickets_surfaced_by_recon": len(surfaced),
        "wrong_but_auto_confirmed": len(wrong & confirmed_ids),
        "wrong_only_in_counterparty": len(cp_only),
    }


def main() -> None:
    """Run extraction, booking and reconciliation end to end from the command line."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["truth", "baseline", "agent"], default="baseline")
    ap.add_argument("--db", default=DEFAULT_URL)
    ap.add_argument("--data", default=str(ROOT / "data" / "test_set.jsonl"))
    ap.add_argument("--model", default=None)
    a = ap.parse_args()

    rows = [json.loads(line) for line in open(a.data)]
    tickets = extract_all(a.engine, rows, a.model)
    store = TradeStore(a.db)
    stats = build_book(store, rows, tickets, actor=actor_for(a.engine, a.model))
    confirms, injected = generate_confirms(rows)
    store.load_confirms(confirms)
    recon = reconcile(store)
    score = score_recon(rows, tickets, recon, injected, store)
    report = {"engine": a.engine, **stats, "matched": recon["matched"], "break_counts": recon["break_counts"], **score}

    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    (out / f"pipeline_{a.engine}.json").write_text(json.dumps({**report, "breaks": recon["breaks"]}, indent=2))
    md = [
        f"## Pipeline: {a.engine}",
        "",
        "| | |",
        "|---|---|",
        f"| Trades captured | {stats['captured']} |",
        f"| Confirmed (no flags) / left for review | {stats['auto_confirmed_clean']} / {stats['flagged_for_review']} |",
        f"| Matched to exchange | {recon['matched']} |",
        f"| Breaks | {', '.join(f'{k} {v}' for k, v in sorted(recon['break_counts'].items()))} |",
        f"| Injected breaks found | {score['injected_breaks_found']} / {score['injected_breaks']} |",
        f"| Wrong tickets in book | {score['tickets_wrong']} |",
        f"| ...passed the checks and were auto-confirmed | {score['wrong_but_auto_confirmed']} |",
        f"| ...surfaced by reconciliation | {score['wrong_tickets_surfaced_by_recon']} |",
        f"| ...wrong only in counterparty (exchange can't see it) | {score['wrong_only_in_counterparty']} |",
    ]
    (out / f"pipeline_{a.engine}.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()

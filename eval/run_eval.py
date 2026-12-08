"""Score an extractor against the labelled test set.

    python -m eval.run_eval --engine baseline
    python -m eval.run_eval --engine agent --model anthropic:claude-sonnet-5-5

Metrics
- Status accuracy, with a confusion matrix (done / cancelled / discussed).
- False bookings: chats with no standing trade that the extractor booked as DONE. The
  costliest error on a desk, so reported on its own.
- Missed trades: real trades the extractor did not book.
- Field accuracy on the trades both sides agree are DONE; ticket exact-match over all real trades.
- Flag precision and recall: flags are recomputed by tradechat.validate from the predicted
  ticket and compared with the flags the true ticket should raise.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

from tradechat.schema import SCORED_FIELDS, Chat, Status, TradeTicket
from tradechat.validate import validate

ROOT = Path(__file__).resolve().parent.parent


def same(a, b) -> bool:
    """Compare two field values, treating floats as equal within rounding."""
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and abs(float(a) - float(b)) < 1e-6
    return a == b


def field_value(t: TradeTicket, f: str):
    """Read a ticket field as a plain value (enums become their string)."""
    v = getattr(t, f)
    return v.value if hasattr(v, "value") else v


def score(rows: list[dict], preds: list[TradeTicket | None]) -> dict:
    """Score predicted tickets against the truth: exact match, per-field accuracy, status, flags, bookings."""
    n = len(rows)
    confusion = Counter()
    field_hits, field_total = Counter(), Counter()
    exact_by_scn = defaultdict(lambda: [0, 0])
    flag_tp = flag_fp = flag_fn = 0
    false_bookings, missed, errors, failures = [], [], 0, []

    for row, pred in zip(rows, preds):
        truth = TradeTicket.model_validate(row["truth"])
        cid, scn = row["chat"]["chat_id"], row["scenario"]
        if pred is None:
            errors += 1
            pred = TradeTicket(status=Status.DISCUSSED)
        confusion[(truth.status.value, pred.status.value)] += 1

        if pred.status == Status.DONE and truth.status != Status.DONE:
            false_bookings.append(cid)
        if truth.status == Status.DONE and pred.status != Status.DONE:
            missed.append(cid)

        if truth.status == Status.DONE:
            wrong = []
            if pred.status == Status.DONE:
                for f in SCORED_FIELDS:
                    field_total[f] += 1
                    if same(field_value(truth, f), field_value(pred, f)):
                        field_hits[f] += 1
                    else:
                        wrong.append(f"{f}: want {field_value(truth, f)!r} got {field_value(pred, f)!r}")
            else:
                wrong.append(f"status: want done got {pred.status.value}")
            exact_by_scn[scn][1] += 1
            if not wrong:
                exact_by_scn[scn][0] += 1
            else:
                failures.append({"chat_id": cid, "scenario": scn, "errors": wrong})

            want = set(row["expected_flags"])
            got = {f["flag"] for f in validate(pred)}
            flag_tp += len(want & got)
            flag_fp += len(got - want)
            flag_fn += len(want - got)
        else:
            exact_by_scn[scn][1] += 1
            if pred.status == truth.status:
                exact_by_scn[scn][0] += 1
            else:
                failures.append(
                    {
                        "chat_id": cid,
                        "scenario": scn,
                        "errors": [f"status: want {truth.status.value} got {pred.status.value}"],
                    }
                )

    n_done = sum(v for (t, _), v in confusion.items() if t == "done")
    n_not_done = n - n_done
    exact_done = sum(
        1
        for r, p in zip(rows, preds)
        if r["truth"]["status"] == "done"
        and p is not None
        and p.status == Status.DONE
        and all(same(field_value(TradeTicket.model_validate(r["truth"]), f), field_value(p, f)) for f in SCORED_FIELDS)
    )
    return {
        "n_chats": n,
        "n_real_trades": n_done,
        "errors": errors,
        "status_accuracy": round(sum(v for (t, p), v in confusion.items() if t == p) / max(n, 1), 4),
        "false_bookings": len(false_bookings),
        "false_booking_rate": round(len(false_bookings) / max(n_not_done, 1), 4),
        "missed_trades": len(missed),
        "ticket_exact_match": round(exact_done / max(n_done, 1), 4),
        "field_accuracy": {f: round(field_hits[f] / field_total[f], 4) for f in SCORED_FIELDS if field_total[f]},
        "flag_precision": round(flag_tp / max(flag_tp + flag_fp, 1), 4),
        "flag_recall": round(flag_tp / max(flag_tp + flag_fn, 1), 4),
        "confusion": {f"{t}->{p}": v for (t, p), v in sorted(confusion.items())},
        "correct_by_scenario": {k: f"{a}/{b}" for k, (a, b) in sorted(exact_by_scn.items())},
        "false_booking_ids": false_bookings,
        "failures": failures,
    }


def to_markdown(name: str, s: dict) -> str:
    """Format a score as a markdown table for the CI summary."""
    lines = [
        f"## {name}",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Chats | {s['n_chats']} ({s['n_real_trades']} real trades) |",
        f"| Status accuracy | {s['status_accuracy']:.1%} |",
        f"| False bookings | {s['false_bookings']} ({s['false_booking_rate']:.1%} of chats with no standing trade) |",
        f"| Missed trades | {s['missed_trades']} |",
        f"| Ticket exact match (all fields right) | {s['ticket_exact_match']:.1%} |",
        f"| Flag precision / recall | {s['flag_precision']:.1%} / {s['flag_recall']:.1%} |",
        f"| Run errors | {s['errors']} |",
        *(
            [
                f"| Completed / failed | {s['usage']['completed']} / {s['usage']['failed']} |",
                f"| Model calls, tokens in/out | {s['usage']['model_calls']}, {s['usage']['input_tokens']:,} / {s['usage']['output_tokens']:,} |",
                f"| Avg seconds per chat | {s['usage']['avg_seconds']} |",
            ]
            if "usage" in s
            else []
        ),
        "",
        "| Field | Accuracy |",
        "|---|---|",
        *[f"| {f} | {v:.1%} |" for f, v in s["field_accuracy"].items()],
        "",
        "| Scenario | Correct |",
        "|---|---|",
        *[f"| {k} | {v} |" for k, v in s["correct_by_scenario"].items()],
    ]
    return "\n".join(lines) + "\n"


def run_baseline(chats: list[Chat]):
    """Extract every chat with the rule-based baseline."""
    from tradechat.baseline import extract

    return [extract(c) for c in chats], [{} for _ in chats]


def run_agent(chats: list[Chat], model: str, concurrency: int):
    """Extract every chat with the LLM agent and return the tickets with usage."""
    from tradechat.agent import extract_many

    out = asyncio.run(extract_many(chats, model=model, concurrency=concurrency))
    return [t for t, _ in out], [meta for _, meta in out]


def main() -> None:
    """Run the futures extraction eval from the command line."""
    from tradechat.mcp_agent import setup_logging

    setup_logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["baseline", "agent"], default="baseline")
    ap.add_argument("--data", default=str(ROOT / "data" / "test_set.jsonl"))
    ap.add_argument("--model", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--concurrency", type=int, default=None)
    a = ap.parse_args()

    rows = [json.loads(line) for line in open(a.data)][: a.limit]
    chats = [Chat.model_validate(r["chat"]) for r in rows]
    t0 = time.time()
    if a.engine == "baseline":
        preds, meta = run_baseline(chats)
        name = "baseline (rules)"
    else:
        from tradechat.agent import DEFAULT_MODEL

        model = a.model or DEFAULT_MODEL
        preds, meta = run_agent(chats, model, a.concurrency)
        name = f"agent ({model})"
    # Score only the items the engine actually completed; failures are reported, not counted as wrong answers.
    done = [i for i, m in enumerate(meta) if "error" not in m]
    s = score([rows[i] for i in done], [preds[i] for i in done])
    s["engine"], s["seconds"] = name, round(time.time() - t0, 1)
    tool_counts = Counter(t for m in meta for t in m.get("tool_calls", []))
    if tool_counts:
        s["tool_calls"] = dict(tool_counts)
    if a.engine == "agent":
        from tradechat.mcp_agent import usage_summary

        s["usage"] = usage_summary(meta)
        # Per-item detail, so a wrong or failed item can be diagnosed from the published results.
        s["items"] = [
            {
                "chat_id": r["chat"]["chat_id"],
                "scenario": r["scenario"],
                "truth": r["truth"],
                "pred": p.model_dump(mode="json") if p is not None else None,
                "tool_calls": m.get("tool_calls"),
                "error": m.get("error"),
                "trace": m.get("trace"),
            }
            for r, p, m in zip(rows, preds, meta, strict=True)
        ]

    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    slug = (
        a.engine
        if a.engine == "baseline"
        else f"agent_{(a.model or DEFAULT_MODEL).replace(':', '_').replace('/', '_')}"
    )
    (out / f"{slug}.json").write_text(json.dumps(s, indent=2))
    (out / f"{slug}.md").write_text(to_markdown(name, s))
    print(to_markdown(name, s))
    print(f"full results: results/{slug}.json")


if __name__ == "__main__":
    main()

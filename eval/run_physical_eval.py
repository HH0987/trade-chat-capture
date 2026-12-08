"""Score physical deal capture, including how much can safely be booked with no human check.

    python -m eval.run_physical_eval --engine truth    # sanity check: flags and routing on correct deals
    python -m eval.run_physical_eval --engine recap    # code-only: parse the recap email, nothing else
    python -m eval.run_physical_eval --engine agent    # LLM reads the whole thread (needs an API key)

Routing policies (who gets booked without a person looking):
- one_source: the engine says agreed and no rule fires.
- two_source: as above, AND a recap exists, AND the recap parsed by code agrees with the
  engine's reading of the chat on every term, AND every value has a verified quote.
The question each policy answers: of the deals booked automatically, how many were wrong?
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from pathlib import Path

from tradechat.physical.recap_parser import parse_recap
from tradechat.physical.routing import assess
from tradechat.physical.schema import DealStatus, PhysicalDeal, PhysicalExtraction, Thread
from tradechat.physical.validate import COMPARE, diff_fields, enrich

ROOT = Path(__file__).resolve().parent.parent
FIELDS = COMPARE + ["counterparty_trader", "counterparty"]
NO_TRUTH_FLAGS = {"EVIDENCE_NOT_FOUND", "EVIDENCE_MISSING"}


def wrong_fields(pred: PhysicalDeal, truth: PhysicalDeal) -> list[str]:
    """Names of the deal terms where the prediction differs from the truth."""
    out = diff_fields(pred, truth)
    out += [f for f in ("counterparty_trader", "counterparty") if getattr(pred, f) != getattr(truth, f)]
    return out


def correct(pred: PhysicalDeal | None, truth: PhysicalDeal) -> bool:
    """Return True if the predicted deal matches the truth on every term."""
    if pred is None or pred.status != truth.status:
        return False
    return truth.status == DealStatus.NOT_AGREED or not wrong_fields(pred, truth)


def score(rows, extractions, assessments) -> dict:
    """Score physical extractions: status, exact match, recap mismatches, and what each routing policy would book."""
    n = len(rows)
    st = Counter()
    field_ok, field_n = Counter(), Counter()
    by_scn = defaultdict(lambda: [0, 0])
    false_agree, missed = [], []
    mm_tp = mm_fp = mm_fn = 0
    fl_tp = fl_fp = fl_fn = 0
    auto = {"one_source": [0, 0], "two_source": [0, 0]}  # [booked, wrong]
    failures, evidence_bad = [], 0

    for row, x, a in zip(rows, extractions, assessments):
        truth = PhysicalDeal.model_validate(row["truth"])
        pred = x.deal if x else None
        ps = pred.status.value if pred else "none"
        st[(truth.status.value, ps)] += 1
        if ps == "agreed" and truth.status != DealStatus.AGREED:
            false_agree.append(row["thread"]["thread_id"])
        if truth.status == DealStatus.AGREED and ps != "agreed":
            missed.append(row["thread"]["thread_id"])
        ok = correct(pred, truth)
        by_scn[row["scenario"]][1] += 1
        by_scn[row["scenario"]][0] += ok
        if not ok:
            why = (
                wrong_fields(pred, truth)
                if pred and pred.status == truth.status
                else [f"status {ps} vs {truth.status.value}"]
            )
            failures.append({"id": row["thread"]["thread_id"], "scenario": row["scenario"], "wrong": why})
        if truth.status != DealStatus.NOT_AGREED and pred and pred.status == truth.status:
            for f in FIELDS:
                field_n[f] += 1
                field_ok[f] += f not in wrong_fields(pred, truth)

        want = set(row["expected_flags"])
        got = set(a["flags"]) - NO_TRUTH_FLAGS - {"NO_OUTPUT"}
        evidence_bad += bool(set(a["flags"]) & NO_TRUTH_FLAGS)
        fl_tp += len(want & got)
        fl_fp += len(got - want)
        fl_fn += len(want - got)
        w, g = "RECAP_MISMATCH" in want, "RECAP_MISMATCH" in got
        mm_tp += w and g
        mm_fp += g and not w
        mm_fn += w and not g
        for pol, key in (("one_source", "auto_one"), ("two_source", "auto_two")):
            if a[key]:
                auto[pol][0] += 1
                auto[pol][1] += not ok

    n_agreed = sum(v for (t, _), v in st.items() if t == "agreed")
    exact = sum(
        1
        for r, x in zip(rows, extractions)
        if r["truth"]["status"] == "agreed" and correct(x.deal if x else None, PhysicalDeal.model_validate(r["truth"]))
    )
    pct = lambda a, b: round(a / b, 4) if b else 0.0  # noqa: E731
    return {
        "n_threads": n,
        "n_agreed": n_agreed,
        "status_accuracy": pct(sum(v for (t, p), v in st.items() if t == p), n),
        "false_agreements": len(false_agree),
        "missed_agreements": len(missed),
        "deal_exact_match": pct(exact, n_agreed),
        "field_accuracy": {f: pct(field_ok[f], field_n[f]) for f in FIELDS if field_n[f]},
        "recap_mismatch_precision": pct(mm_tp, mm_tp + mm_fp),
        "recap_mismatch_recall": pct(mm_tp, mm_tp + mm_fn),
        "flag_precision": pct(fl_tp, fl_tp + fl_fp),
        "flag_recall": pct(fl_tp, fl_tp + fl_fn),
        "evidence_problems": evidence_bad,
        "routing": {p: {"auto_booked": b, "auto_rate": pct(b, n), "wrong_among_auto": w} for p, (b, w) in auto.items()},
        "correct_by_scenario": {k: f"{a}/{b}" for k, (a, b) in sorted(by_scn.items())},
        "status_confusion": {f"{t}->{p}": v for (t, p), v in sorted(st.items())},
        "failures": failures,
    }


def to_md(name: str, s: dict) -> str:
    """Format a score as markdown for the CI summary."""
    r = s["routing"]
    lines = [
        f"## Physical deals: {name}",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Threads | {s['n_threads']} ({s['n_agreed']} agreed deals) |",
        f"| Status accuracy | {s['status_accuracy']:.1%} |",
        f"| False agreements (booked a deal that wasn't firm) | {s['false_agreements']} |",
        f"| Missed agreements | {s['missed_agreements']} |",
        f"| Deal exact match (every term right) | {s['deal_exact_match']:.1%} |",
        f"| Recap mismatches caught (precision / recall) | {s['recap_mismatch_precision']:.1%} / {s['recap_mismatch_recall']:.1%} |",
        f"| Flag precision / recall | {s['flag_precision']:.1%} / {s['flag_recall']:.1%} |",
        f"| Threads with evidence problems | {s['evidence_problems']} |",
        f"| Auto-booked, one source | {r['one_source']['auto_booked']} ({r['one_source']['auto_rate']:.0%}), {r['one_source']['wrong_among_auto']} wrong |",
        f"| Auto-booked, two sources agree | {r['two_source']['auto_booked']} ({r['two_source']['auto_rate']:.0%}), {r['two_source']['wrong_among_auto']} wrong |",
        *(
            [
                f"| Completed / failed | {s['usage']['completed']} / {s['usage']['failed']} |",
                f"| Model calls, tokens in/out | {s['usage']['model_calls']}, {s['usage']['input_tokens']:,} / {s['usage']['output_tokens']:,} |",
                f"| Avg seconds per thread | {s['usage']['avg_seconds']} |",
            ]
            if "usage" in s
            else []
        ),
        "",
        "| Scenario | Correct |",
        "|---|---|",
        *[f"| {k} | {v} |" for k, v in s["correct_by_scenario"].items()],
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    """Run the physical deal eval from the command line."""
    from tradechat.mcp_agent import setup_logging

    setup_logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["truth", "recap", "agent"], default="recap")
    ap.add_argument("--data", default=str(ROOT / "data" / "physical_test.jsonl"))
    ap.add_argument("--model", default=None)
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()

    rows = [json.loads(line) for line in open(a.data)][: a.limit]
    threads = [Thread.model_validate(r["thread"]) for r in rows]
    if a.engine == "truth":
        xs = [PhysicalExtraction(deal=PhysicalDeal.model_validate(r["truth"])) for r in rows]
        name, has_ev = "correct deals (sanity check)", False
    elif a.engine == "recap":
        xs = []
        for t in threads:
            d = parse_recap(t)
            xs.append(
                PhysicalExtraction(deal=enrich(d))
                if d
                else PhysicalExtraction(deal=PhysicalDeal(status=DealStatus.NOT_AGREED))
            )
        name, has_ev = "recap parser only (no model)", False
    else:
        from tradechat.physical.agent import DEFAULT_MODEL, extract_many

        out = asyncio.run(extract_many(threads, model=a.model or DEFAULT_MODEL))
        metas = [m for _, m in out]
        all_rows = rows
        done = [i for i, m in enumerate(metas) if "error" not in m]
        rows, threads = [rows[i] for i in done], [threads[i] for i in done]
        xs = [out[i][0] for i in done]
        name, has_ev = f"agent ({a.model or DEFAULT_MODEL})", True

    assessments = [assess(t, x, has_ev, a.engine) for t, x in zip(threads, xs)]
    s = score(rows, xs, assessments)
    if a.engine == "agent":
        from tradechat.mcp_agent import usage_summary

        s["usage"] = usage_summary(metas)
        done_ids = {r["thread"]["thread_id"] for r in rows}
        by_id = {r["thread"]["thread_id"]: (x, asmt) for r, x, asmt in zip(rows, xs, assessments, strict=True)}
        s["items"] = []
        for r, m in zip(all_rows, metas, strict=True):
            tid = r["thread"]["thread_id"]
            x, asmt = by_id.get(tid, (None, None)) if tid in done_ids else (None, None)
            s["items"].append(
                {
                    "thread_id": tid,
                    "scenario": r["scenario"],
                    "truth": r["truth"],
                    "pred": x.deal.model_dump(mode="json") if x else None,
                    "evidence": [e.model_dump() for e in x.evidence] if x else None,
                    "flags": asmt["flags"] if asmt else None,
                    "tool_calls": m.get("tool_calls"),
                    "error": m.get("error"),
                    "trace": m.get("trace"),
                }
            )
    s["engine"] = name
    out_dir = ROOT / "results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"physical_{a.engine}.json").write_text(json.dumps(s, indent=2, default=str))
    (out_dir / f"physical_{a.engine}.md").write_text(to_md(name, s))
    print(to_md(name, s))


if __name__ == "__main__":
    main()

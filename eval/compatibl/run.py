"""Run the CompatibL TradeEntry benchmark: their baseline and ours, scored by their rules.

    python -m eval.compatibl.run --solution both --trials 10        # live, on TRADECHAT_MODEL
    python -m eval.compatibl.run --rescore results/compatibl_*.json  # re-score recorded outputs

Each solution runs every trade ``--trials`` times (the hackathon scored 10). The JSON written to
results/ holds every output, so scores can be re-checked without calling the model again.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

from .score import FIELDS, Output, Trade, bootstrap_ci, field_matches, load_trades, score

RESULTS = Path("results")
# The answer key reads "Sell SOFR swap at 3.5%" as us paying fixed. Under market convention
# (and the key's own trade 1, where "long" = pay fixed) selling a swap means receiving fixed.
# We score against the key as published, and also report the score with this one trade flipped.
KEY_DOUBT = {
    6: {
        "pay_leg_fixed_rate_pct": None,
        "rec_leg_fixed_rate_pct": "3.5",
        "pay_leg_float_index": "SOFR",
        "rec_leg_float_index": None,
    }
}


async def run_solution(solution: Any, trades: list[Trade], trials: int, concurrency: int) -> dict[int, list[Output]]:
    """Every trade x trial through the solution; failed calls are recorded as empty outputs."""
    sem = asyncio.Semaphore(concurrency)
    outputs: dict[int, list[Output]] = {t.trade_id: [] for t in trades}

    async def one(t: Trade) -> None:
        async with sem:
            try:
                out = await solution.extract(t.text)
            except Exception as e:  # a failed call scores zero, as in the hackathon
                print(f"  trade {t.trade_id}: {type(e).__name__}: {str(e)[:200]}")
                out = {f: None for f in FIELDS} | {"_error": str(e)[:500]}
            outputs[t.trade_id].append(out)

    for trial in range(trials):
        print(f"{solution.name}: trial {trial + 1}/{trials}", flush=True)
        await asyncio.gather(*(one(t) for t in trades))
    return outputs


def corrected(trades: list[Trade]) -> list[Trade]:
    """Return the trades with the doubtful key entry flipped to market convention."""
    return [Trade(t.trade_id, t.text, t.expected | KEY_DOUBT.get(t.trade_id, {})) for t in trades]


def report(name: str, trades: list[Trade], outputs: dict[int, list[Output]]) -> dict[str, Any]:
    """Score, interval, per-trade and per-field results, and every miss."""
    s = score(trades, outputs)
    lo, hi = bootstrap_ci(s.per_trade, len(FIELDS) * s.trials)
    alt = score(corrected(trades), outputs)
    misses: dict[str, int] = {}
    for t in trades:
        for out in outputs.get(t.trade_id, []):
            for f in FIELDS:
                if not field_matches(f, out.get(f), t.expected[f]):
                    k = f"trade {t.trade_id} {f}: got {out.get(f)!r}, key {t.expected[f]!r}"
                    misses[k] = misses.get(k, 0) + 1
    errors = sum(1 for runs in outputs.values() for o in runs if "_error" in o)
    print(f"\n## {name}: {s.pct:.1f}% of fields ({s.total}/{s.max_total}), 95% CI {lo:.1f}–{hi:.1f}")
    print(f"   with trade 6's key read by market convention: {alt.pct:.1f}%   failed calls: {errors}")
    print(
        "   per trade: " + ", ".join(f"{k}: {100 * v / (len(FIELDS) * s.trials):.0f}%" for k, v in s.per_trade.items())
    )
    for k, n in sorted(misses.items(), key=lambda kv: -kv[1])[:25]:
        print(f"   {n:>2}x {k}")
    return {
        "solution": name,
        "score_pct": round(s.pct, 2),
        "ci95": [round(lo, 2), round(hi, 2)],
        "score_pct_key_trade6_convention": round(alt.pct, 2),
        "matched": s.total,
        "max": s.max_total,
        "trials": s.trials,
        "failed_calls": errors,
        "per_trade_pct": {k: round(100 * v / (len(FIELDS) * s.trials), 1) for k, v in s.per_trade.items()},
        "per_field_pct": {k: round(100 * v / (len(trades) * s.trials), 1) for k, v in s.per_field.items()},
        "misses": misses,
    }


def main() -> None:
    """Run or re-score the benchmark."""
    from .solutions import Baseline, Ours

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--solution", choices=("baseline", "ours", "both"), default="both")
    ap.add_argument("--trials", type=int, default=10)
    ap.add_argument("--trades", default="", help="comma-separated ids; default all 12")
    ap.add_argument("--rescore", nargs="*", help="re-score recorded result files instead of calling the model")
    args = ap.parse_args()

    trades = load_trades()
    if args.trades:
        keep = {int(x) for x in args.trades.split(",")}
        trades = [t for t in trades if t.trade_id in keep]

    if args.rescore:
        for path in args.rescore:
            rec = json.loads(Path(path).read_text())
            outputs = {int(k): v for k, v in rec["outputs"].items()}
            report(rec["report"]["solution"], [t for t in trades if t.trade_id in outputs], outputs)
        return

    from tradechat.settings import settings

    cfg = settings()
    chosen = {"baseline": [Baseline], "ours": [Ours], "both": [Baseline, Ours]}[args.solution]
    RESULTS.mkdir(exist_ok=True)
    for cls in chosen:
        solution = cls()
        started = time.time()
        outputs = asyncio.run(run_solution(solution, trades, args.trials, cfg.concurrency))
        rep = report(solution.name, trades, outputs)
        rep |= {"model": cfg.model, "seconds": round(time.time() - started)}
        out_path = RESULTS / f"compatibl_{solution.name}_{time.strftime('%Y%m%dT%H%M%S')}.json"
        out_path.write_text(json.dumps({"report": rep, "outputs": outputs}, indent=2, ensure_ascii=False))
        print(f"   saved {out_path}")


if __name__ == "__main__":
    main()

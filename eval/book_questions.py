"""Question-answering eval over the trade book.

The book is built from the test set's correct tickets (so this measures question answering,
not extraction). Each question's answer is computed here in raw SQL, separately from the
Python in tradechat/book.py that backs the MCP tools.

    python -m eval.book_questions --engine tools   # check the tools against the SQL (no API key)
    python -m eval.book_questions --engine agent   # the LLM agent answering in plain English
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
from pathlib import Path

import sqlalchemy as sa

from tradechat import book
from tradechat.pipeline import build_book
from tradechat.refdata import CONTRACT_SPECS, COUNTERPARTIES
from tradechat.schema import TradeTicket
from tradechat.store import DEFAULT_URL, TradeStore

ROOT = Path(__file__).resolve().parent.parent
LIVE = "('inferred','confirmed')"
MONTH_NAMES = {
    "JAN": "January",
    "FEB": "February",
    "MAR": "March",
    "APR": "April",
    "MAY": "May",
    "JUN": "June",
    "JUL": "July",
    "AUG": "August",
    "SEP": "September",
    "OCT": "October",
    "NOV": "November",
    "DEC": "December",
}
PRODUCT_NAMES = {"BRENT": "Brent", "WTI": "WTI", "GASOIL": "gasoil", "TTF": "TTF", "HH": "Henry Hub"}

LEGS_SQL = f"""
  SELECT product, CASE WHEN structure='spread' THEN substr(tenor,1,5) ELSE tenor END AS m,
         CASE WHEN side='buy' THEN volume_lots ELSE -volume_lots END AS lots, state
  FROM trades WHERE state IN {LIVE}
  UNION ALL
  SELECT product, substr(tenor,7,5), CASE WHEN side='buy' THEN -volume_lots ELSE volume_lots END, state
  FROM trades WHERE state IN {LIVE} AND structure='spread'
"""

MTM_SQL = f"""
  SELECT COALESCE(SUM(CASE WHEN t.side='buy' THEN 1 ELSE -1 END * t.volume_lots * :lot *
         ((CASE WHEN t.structure='spread' THEN c1.price - c2.price ELSE c1.price END) - t.price)), 0)
  FROM trades t
  JOIN market_curves c1 ON c1.product=t.product
       AND c1.tenor = CASE WHEN t.structure='spread' THEN substr(t.tenor,1,5) ELSE t.tenor END
  LEFT JOIN market_curves c2 ON c2.product=t.product AND t.structure='spread' AND c2.tenor=substr(t.tenor,7,5)
  WHERE t.state IN {LIVE} AND t.product=:p
"""


def tenor_words(t: str) -> str:
    """Write a tenor the way a person would say it, e.g. MAR27 -> 'March 2027'."""
    return f"{MONTH_NAMES[t[:3]]} 20{t[3:]}"


def make_questions(store: TradeStore, n: int = 50, seed: int = 3) -> list[dict]:
    """Build a seeded set of natural-language questions about the book, each with a structured spec."""
    rng = random.Random(seed)
    trades = store.trades()
    pts = sorted({(r["product"], m) for r in trades for m in r["tenor"].split("/")})
    cps = sorted({r["counterparty"] for r in trades if r["counterparty"]})
    qs = []

    def add(text, kind, sql, params, args, unit, tol=0.01):
        qs.append(
            {
                "id": f"q{len(qs) + 1:02d}",
                "question": text,
                "kind": kind,
                "sql": sql,
                "params": params,
                "args": args,
                "unit": unit,
                "tol": tol,
            }
        )

    templates = [
        "pos",
        "pos_product",
        "count_cp",
        "bought_cp",
        "unconfirmed",
        "mtm",
        "shift",
        "largest",
        "pos_confirmed",
        "pos_plain",
    ]
    for i in range(n):
        k = templates[i % len(templates)]
        if k in ("pos", "pos_confirmed"):
            p, t = rng.choice(pts)
            conf = k == "pos_confirmed"
            sql = f"SELECT COALESCE(SUM(lots),0) FROM ({LEGS_SQL}) x WHERE product=:p AND m=:t" + (
                " AND state='confirmed'" if conf else ""
            )
            add(
                f"What's our net {'confirmed ' if conf else ''}{PRODUCT_NAMES[p]} position in {tenor_words(t)}, in lots?",
                k,
                sql,
                {"p": p, "t": t},
                {"product": p, "tenor": t, "confirmed": conf},
                "lots",
            )
        elif k == "pos_plain":
            p = rng.choice(list(CONTRACT_SPECS))
            t = rng.choice([x for x in ["JAN27", "JUN27", "DEC27"] if (p, x) not in pts] or ["DEC27"])
            sql = f"SELECT COALESCE(SUM(lots),0) FROM ({LEGS_SQL}) x WHERE product=:p AND m=:t"
            add(
                f"How long or short are we {PRODUCT_NAMES[p]} {tenor_words(t)}?",
                "pos",
                sql,
                {"p": p, "t": t},
                {"product": p, "tenor": t, "confirmed": False},
                "lots",
            )
        elif k == "pos_product":
            p = rng.choice(list(CONTRACT_SPECS))
            sql = f"SELECT COALESCE(SUM(lots),0) FROM ({LEGS_SQL}) x WHERE product=:p"
            add(
                f"Across all months, what's our net {PRODUCT_NAMES[p]} position in lots?",
                k,
                sql,
                {"p": p},
                {"product": p},
                "lots",
            )
        elif k == "count_cp":
            c = rng.choice(cps)
            sql = f"SELECT COUNT(*) FROM trades WHERE state IN {LIVE} AND counterparty=:c"
            add(
                f"How many trades have we done with {COUNTERPARTIES[c]['name']} today?",
                k,
                sql,
                {"c": c},
                {"counterparty": c},
                "trades",
                0,
            )
        elif k == "bought_cp":
            c = rng.choice(cps)
            side = rng.choice(["buy", "sell"])
            sql = (
                f"SELECT COALESCE(SUM(volume_lots),0) FROM trades WHERE state IN {LIVE} AND counterparty=:c AND side=:s"
            )
            verb = "bought from" if side == "buy" else "sold to"
            add(
                f"In total, how many lots have we {verb} {COUNTERPARTIES[c]['name']} today?",
                k,
                sql,
                {"c": c, "s": side},
                {"counterparty": c, "side": side},
                "lots",
            )
        elif k == "unconfirmed":
            sql = "SELECT COUNT(*) FROM trades WHERE state='inferred'"
            add(
                rng.choice(
                    [
                        "How many trades are still waiting for someone to confirm them?",
                        "How many tickets are unconfirmed right now?",
                    ]
                ),
                k,
                sql,
                {},
                {},
                "trades",
                0,
            )
        elif k == "mtm":
            p = rng.choice(list(CONTRACT_SPECS))
            ccy = CONTRACT_SPECS[p]["unit"].split("/")[0]
            add(
                f"What's the mark-to-market on our {PRODUCT_NAMES[p]} trades against today's curve, in {ccy}?",
                k,
                MTM_SQL,
                {"p": p, "lot": CONTRACT_SPECS[p]["lot_size"]},
                {"product": p, "ccy": ccy},
                ccy,
                1.0,
            )
        elif k == "shift":
            p = rng.choice(list(CONTRACT_SPECS))
            s = {"BRENT": 1.0, "WTI": 1.0, "GASOIL": 10.0, "TTF": 2.0, "HH": 0.1}[p] * rng.choice([1, -1])
            unit = CONTRACT_SPECS[p]["unit"]
            sql = f"SELECT COALESCE(SUM(lots),0) * :lot * :s FROM ({LEGS_SQL}) x WHERE product=:p"
            add(
                f"If the whole {PRODUCT_NAMES[p]} curve moved {'up' if s > 0 else 'down'} {abs(s)} {unit}, "
                f"what would that do to our P&L?",
                k,
                sql,
                {"p": p, "lot": CONTRACT_SPECS[p]["lot_size"], "s": s},
                {"product": p, "shift": s},
                unit.split("/")[0],
                1.0,
            )
        elif k == "largest":
            p = rng.choice(sorted({r["product"] for r in trades}))
            sql = f"SELECT COALESCE(MAX(volume_lots),0) FROM trades WHERE state IN {LIVE} AND product=:p"
            add(
                f"What was our biggest {PRODUCT_NAMES[p]} trade today, in lots?",
                k,
                sql,
                {"p": p},
                {"product": p},
                "lots",
            )
    return qs


def sql_answer(store: TradeStore, q: dict) -> float:
    """Answer a question with hand-written SQL, independent of the agent's tools, as the reference."""
    with store.engine.connect() as cx:
        return float(cx.execute(sa.text(q["sql"]), q["params"]).scalar())


def tool_answer(store: TradeStore, q: dict) -> float:
    """Answer the question by calling the MCP tools directly, with no model involved."""
    a, k = q["args"], q["kind"]
    if k in ("pos", "pos_confirmed"):
        rows = book.positions(store, a["product"], a["tenor"], include_unconfirmed=not a["confirmed"])
        return sum(r["net_lots"] for r in rows)
    if k == "pos_product":
        return sum(r["net_lots"] for r in book.positions(store, a["product"]))
    if k == "count_cp":
        return len(book.list_trades(store, counterparty=a["counterparty"]))
    if k == "bought_cp":
        return sum(t["volume_lots"] for t in book.list_trades(store, counterparty=a["counterparty"], side=a["side"]))
    if k == "unconfirmed":
        return len(book.list_trades(store, state="inferred"))
    if k == "mtm":
        return book.mark_to_market(store, a["product"])["mtm_by_currency"].get(a["ccy"], 0.0)
    if k == "shift":
        return book.curve_shift_pnl(store, a["product"], a["shift"])["pnl_change"]
    if k == "largest":
        return max((t["volume_lots"] for t in book.list_trades(store, product=a["product"])), default=0.0)
    raise ValueError(k)


def close(x, y, tol) -> bool:
    """Return True if two answers match within a tolerance."""
    return x is not None and abs(x - y) <= max(tol, 1e-6)


def main() -> None:
    """Ask the questions via the tools or the agent and score them against the SQL answers."""
    from tradechat.mcp_agent import setup_logging

    setup_logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["tools", "agent"], default="tools")
    ap.add_argument("--db", default=DEFAULT_URL)
    ap.add_argument("--data", default=str(ROOT / "data" / "test_set.jsonl"))
    ap.add_argument("--model", default=None)
    ap.add_argument("--n", type=int, default=50)
    a = ap.parse_args()

    rows = [json.loads(line) for line in open(a.data)]
    store = TradeStore(a.db)
    build_book(store, rows, [TradeTicket.model_validate(r["truth"]) for r in rows], actor="truth")
    qs = make_questions(store, a.n)
    truths = [sql_answer(store, q) for q in qs]

    if a.engine == "tools":
        got = [tool_answer(store, q) for q in qs]
        meta = [{} for _ in qs]
        name = "tools called directly"
    else:
        from tradechat.agent import DEFAULT_MODEL
        from tradechat.ask import ask_many

        out = asyncio.run(ask_many([q["question"] for q in qs], model=a.model or DEFAULT_MODEL, db_url=a.db))
        got = [ans.value if ans else None for ans, _ in out]
        meta = [m for _, m in out]
        name = f"agent ({a.model or DEFAULT_MODEL})"

    results = [
        {
            "id": q["id"],
            "question": q["question"],
            "truth": t,
            "got": g,
            "unit": q["unit"],
            "correct": close(g, t, q["tol"]),
            "meta": m,
        }
        for q, t, g, m in zip(qs, truths, got, meta)
    ]
    # Questions the agent failed to run are reported separately, not scored as wrong.
    ran = [r for r in results if "error" not in (r["meta"] or {})]
    n_ok = sum(r["correct"] for r in ran)
    usage = None
    if a.engine == "agent":
        from tradechat.mcp_agent import usage_summary

        usage = usage_summary(meta)
    out_dir = ROOT / "results"
    out_dir.mkdir(exist_ok=True)
    slug = "book_tools" if a.engine == "tools" else "book_agent"
    (out_dir / f"{slug}.json").write_text(
        json.dumps(
            {"engine": name, "correct": n_ok, "n": len(ran), "usage": usage, "results": results}, indent=2, default=str
        )
    )
    summary = f"## Book questions: {name}\n\n{n_ok}/{len(ran)} answers match the independent SQL\n"
    if usage:
        summary += (
            f"\n{usage['completed']} completed, {usage['failed']} failed; {usage['model_calls']} model calls, "
            f"{usage['input_tokens']:,} tokens in / {usage['output_tokens']:,} out\n"
        )
    (out_dir / f"{slug}.md").write_text(summary)
    print(summary)
    for r in results[:12]:
        mark = "" if r["correct"] else f"  (got {r['got']})"
        print(f"- {r['question']} -> {r['truth']:g} {r['unit']}{mark}")
    wrong = [r for r in results if not r["correct"]]
    if wrong:
        print("\nWrong:")
        for r in wrong:
            print(f"- {r['id']} {r['question']} want {r['truth']} got {r['got']}")


if __name__ == "__main__":
    main()

"""Retrieval eval: score how well document search answers plain-English questions.

Two kinds of question, all over the held-out physical test threads:

- Topic questions, where several threads are right ("which deals fell through because credit
  wasn't approved?"). The right set comes from how each thread was generated, or from what
  its messages actually say, never from the search being tested. Several are worded so the
  answer shares no words with the question ("travelling to Switzerland" -> "Geneva"), which
  only search by meaning can find.
  Scored by precision@5 (how many of the top 5 are right) and recall@10 (how many of the
  right threads appear in the top 10).
- Lookup questions, where one particular cargo is wanted ("the Ekofisk cargo with Halyard
  loading in February"). Scored by hit@5 (is it in the top 5) and MRR (1/rank of the first
  right answer, averaged).

Each question runs three ways: words only, meaning only, and hybrid (both, merged).

With --agent, the topic questions also go to the book agent end to end. It chooses its own
tools: search_documents for what was said, list_physical_deals for where a deal stands (the
book holds every test deal as booked). Scored by how many of the conversations it
cites are right, and whether it cited any right one at all.

    python -m eval.run_retrieval_eval                      # offline hash embedder
    TRADECHAT_EMBED_MODEL=google_genai:gemini-embedding-001 python -m eval.run_retrieval_eval
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tradechat.documents import DocumentStore, SearchMode
from tradechat.embeddings import make_embedder
from tradechat.physical.schema import PhysicalDeal, PhysicalExtraction, Thread
from tradechat.physical.store import PhysicalStore
from tradechat.refdata import COUNTERPARTIES, TRADER_DIRECTORY
from tradechat.store import TradeStore

ROOT = Path(__file__).resolve().parent.parent
MODES: tuple[SearchMode, ...] = ("words", "meaning", "hybrid")
MONTHS = "January February March April May June July August September October November December".split()

Row = dict[str, Any]


def _said(phrase: str) -> Callable[[Row], bool]:
    return lambda r: any(phrase in m["text"].lower() for m in r["thread"]["messages"])


def _scenario(*names: str) -> Callable[[Row], bool]:
    return lambda r: r["scenario"] in names


# (question, how to tell a right answer, needs meaning: the right threads share no key word with it)
TOPICS: list[tuple[str, Callable[[Row], bool], bool]] = [
    ("Which deals fell through because credit or the vessel wasn't approved?", _scenario("subject_failed"), False),
    ("Where did we agree to move the loading dates after the recap went out?", _scenario("laycan_moved"), False),
    ("Which negotiations are still waiting on credit sign-off?", _scenario("subject_open"), False),
    ("Which talks ended with no deal because we couldn't agree?", _scenario("not_agreed"), False),
    ("Who warned that the berth was congested?", _said("congested"), False),
    ("Who mentioned travelling to Switzerland?", _said("geneva"), True),
    ("Which conversations touched on shipping costs?", _said("freight"), True),
    ("Who said their operations people were away?", _said("ops team"), True),
]


def lookup_questions(rows: list[Row], n: int, seed: int) -> list[tuple[str, set[str]]]:
    """Questions asking for one agreed cargo by grade, counterparty name and loading month."""
    agreed = [
        r
        for r in rows
        if r["truth"].get("grade")
        and r["truth"].get("laycan_start")
        and r["truth"].get("counterparty_trader") in TRADER_DIRECTORY  # skip deliberately unknown traders
    ]

    def key(r: Row) -> tuple[str, str, str]:
        t = r["truth"]
        return t["grade"], TRADER_DIRECTORY[t["counterparty_trader"]], t["laycan_start"][5:7]

    rng = random.Random(seed)
    out = []
    for r in rng.sample(agreed, min(n, len(agreed))):
        grade, cp, month = key(r)
        name = COUNTERPARTIES[cp]["name"].split()[0]
        q = rng.choice(
            [
                "the {g} cargo with {c} loading in {m}",
                "find our {g} deal with {c} for {m} loading",
                "{c} {g} {m} cargo",
            ]
        ).format(g=grade.title().replace("_", " "), c=name, m=MONTHS[int(month) - 1])
        out.append((q, {x["thread"]["thread_id"] for x in agreed if key(x) == key(r)}))
    return out


def evaluate(docs: DocumentStore, rows: list[Row], lookups: list[tuple[str, set[str]]]) -> dict[str, Any]:
    """Run every question in every mode and compute the scores."""
    res: dict[str, Any] = {"topics": [], "lookup": {}}
    for q, is_right, needs_meaning in TOPICS:
        right = {r["thread"]["thread_id"] for r in rows if is_right(r)}
        line: dict[str, Any] = {"question": q, "right": len(right), "needs_meaning": needs_meaning}
        for mode in MODES:
            got = [h["doc_id"] for h in docs.search(q, k=10, kind="physical_thread", mode=mode)]
            line[mode] = {
                "p@5": sum(d in right for d in got[:5]) / 5,
                "r@10": sum(d in right for d in got) / len(right),
            }
        res["topics"].append(line)
    for mode in MODES:
        hits = rr = 0.0
        for q, right in lookups:
            got = [h["doc_id"] for h in docs.search(q, k=10, kind="physical_thread", mode=mode)]
            first = next((i for i, d in enumerate(got, 1) if d in right), None)
            hits += first is not None and first <= 5
            rr += 1 / first if first else 0
        res["lookup"][mode] = {"hit@5": hits / len(lookups), "mrr": rr / len(lookups)}
    for mode in MODES:
        ts = [t[mode] for t in res["topics"]]
        res.setdefault("summary", {})[mode] = {
            "topic_p@5": sum(t["p@5"] for t in ts) / len(ts),
            "topic_r@10": sum(t["r@10"] for t in ts) / len(ts),
            "meaning_only_p@5": sum(t[mode]["p@5"] for t in res["topics"] if t["needs_meaning"])
            / sum(t["needs_meaning"] for t in res["topics"]),
            **res["lookup"][mode],
        }
    return res


def agent_eval(db_url: str, rows: list[Row]) -> dict[str, Any]:
    """Ask the book agent each topic question; score the conversations it cites as sources."""
    from tradechat.ask import ask_many

    answers = asyncio.run(ask_many([q for q, _, _ in TOPICS], db_url=db_url))
    items = []
    for (q, is_right, _), (ans, meta) in zip(TOPICS, answers, strict=True):
        right = {r["thread"]["thread_id"] for r in rows if is_right(r)}
        cited = set(ans.sources) if ans else set()
        items.append(
            {
                "question": q,
                "answer": ans.answer if ans else None,
                "cited": sorted(cited),
                "cited_right": len(cited & right),
                "precision": len(cited & right) / len(cited) if cited else 0.0,
                "error": meta.get("error"),
                "tool_calls": meta.get("tool_calls"),
            }
        )
    done = [i for i in items if not i["error"]]
    return {
        "items": items,
        "answered": len(done),
        "source_precision": sum(i["precision"] for i in done) / max(len(done), 1),
        "found_any": sum(i["cited_right"] > 0 for i in done) / max(len(done), 1),
    }


def to_md(name: str, res: dict[str, Any]) -> str:
    """Format the scores as markdown tables."""
    out = [f"### Retrieval eval ({name})", "", "| | words only | meaning only | hybrid |", "|---|---|---|---|"]
    labels = {
        "topic_p@5": "Topic questions: precision@5",
        "topic_r@10": "Topic questions: recall@10",
        "meaning_only_p@5": "...of which no shared words: precision@5",
        "hit@5": "Cargo lookups: hit@5",
        "mrr": "Cargo lookups: MRR",
    }
    for k, label in labels.items():
        out.append(f"| {label} | " + " | ".join(f"{res['summary'][m][k]:.0%}" for m in MODES) + " |")
    out += ["", "| Question | right | words p@5 | meaning p@5 | hybrid p@5 |", "|---|---|---|---|---|"]
    for t in res["topics"]:
        out.append(f"| {t['question']} | {t['right']} | " + " | ".join(f"{t[m]['p@5']:.0%}" for m in MODES) + " |")
    if "agent" in res:
        a = res["agent"]
        out += [
            "",
            f"**Book agent, end to end** ({a['answered']}/{len(TOPICS)} answered): "
            f"{a['source_precision']:.0%} of cited conversations are right; "
            f"cited at least one right conversation for {a['found_any']:.0%} of questions.",
        ]
    return "\n".join(out)


def main() -> None:
    """Load the test threads into a scratch database, index them, and score search."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data" / "physical_test.jsonl"))
    ap.add_argument("--lookups", type=int, default=30)
    ap.add_argument("--db", default=None, help="database URL (default: a temporary SQLite file)")
    ap.add_argument("--agent", action="store_true", help="also ask the book agent (needs a model key)")
    a = ap.parse_args()
    rows = [json.loads(line) for line in open(a.data)]
    with tempfile.TemporaryDirectory() as tmp:
        url = a.db or f"sqlite:///{tmp}/retrieval.db"
        store = TradeStore(url)
        store.reset()
        docs = DocumentStore(store, make_embedder())
        deals = PhysicalStore(store)
        for r in rows:
            thread = Thread.model_validate(r["thread"])
            docs.save_thread(thread)
            # The book holds each deal as booked (the true terms): this eval tests finding and
            # citing, not extraction, which run_physical_eval scores.
            truth = PhysicalExtraction(deal=PhysicalDeal.model_validate(r["truth"]))
            deals.record(thread.thread_id, str(thread.trade_date), thread.our_trader, truth, [], False, "truth")
        docs.index()
        res = evaluate(docs, rows, lookup_questions(rows, a.lookups, seed=5))
        if a.agent:
            res["agent"] = agent_eval(url, rows)
    name = docs.embedder.name
    res["embedder"] = name
    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    slug = "hash" if name == "hash" else "gemini"
    (out / f"retrieval_{slug}.json").write_text(json.dumps(res, indent=2))
    (out / f"retrieval_{slug}.md").write_text(to_md(name, res))
    print(to_md(name, res))


if __name__ == "__main__":
    main()

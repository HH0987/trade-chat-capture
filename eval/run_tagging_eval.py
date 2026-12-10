"""Tagging eval: score whether "list every conversation about X" can be answered completely.

Each held-out physical thread is tagged by topic, and the tags are scored against the right
answer for every thread, which comes from how the thread was generated or what it actually
says, never from the tagger:

- credit_approval / vessel_approval: the deal was made subject to credit approval or vessel
  acceptance, or that approval was given or refused (payment terms like "open credit" don't
  count)
- laycan_change: the loading dates were moved after the deal was agreed
- no_deal: the negotiation ended without a deal
- port_congestion / freight: someone said so
- demurrage: never comes up, so any tag is a false one

Recall is the completeness measure: the share of right conversations the tags find. A list
built from tags is complete exactly when recall is 100%.

With --agent, the book agent is also asked "list every..." questions and scored on how many
of the right conversations it cites. Live run 10 answered two of these by search alone and
cited 2 of 9 and 5 of 14; with tags it should find them all.

    python -m eval.run_tagging_eval --engine keywords
    python -m eval.run_tagging_eval --engine llm --agent        # needs a model key
"""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tradechat.documents import DocumentStore
from tradechat.embeddings import make_embedder
from tradechat.physical.schema import PhysicalDeal, PhysicalExtraction, Thread
from tradechat.physical.store import PhysicalStore
from tradechat.store import TradeStore
from tradechat.tagging import TOPICS, TagStore, tag_documents

ROOT = Path(__file__).resolve().parent.parent
Row = dict[str, Any]


def _said(*phrases: str) -> Callable[[Row], bool]:
    return lambda r: any(p in m["text"].lower() for m in r["thread"]["messages"] for p in phrases)


TRUTH: dict[str, Callable[[Row], bool]] = {
    # Conditional on, granted or refused, as the topic definitions say. (Run 11 first scored
    # only "subject to ..." and so marked 4 correct tags on refusals as wrong.)
    "credit_approval": _said("subject to credit approval", "credit approved", "credit didn't approve"),
    "vessel_approval": _said("subject to vessel acceptance", "vessel not accepted"),
    "laycan_change": lambda r: r["scenario"] == "laycan_moved",
    "no_deal": lambda r: r["truth"]["status"] == "not_agreed",
    "port_congestion": _said("congested"),
    "freight": _said("freight"),
    "demurrage": lambda r: False,
}

AGENT_QUESTIONS = [
    ("List every conversation that touched on shipping costs.", "freight"),
    ("List every negotiation where someone warned about berth congestion.", "port_congestion"),
    ("List every deal that was made conditional on credit approval.", "credit_approval"),
    ("List every negotiation where the loading dates were changed after the deal was agreed.", "laycan_change"),
]


def score(ts: TagStore, rows: list[Row], checked: set[str]) -> dict[str, Any]:
    """Precision and recall per topic, over the conversations that were checked."""
    out: dict[str, Any] = {"topics": {}}
    tp_all = fp_all = fn_all = 0
    for topic, is_right in TRUTH.items():
        right = {r["thread"]["thread_id"] for r in rows if is_right(r)} & checked
        got = {c["doc_id"] for c in ts.by_topic(topic)["conversations"]} & checked
        tp, fp, fn = len(got & right), len(got - right), len(right - got)
        tp_all, fp_all, fn_all = tp_all + tp, fp_all + fp, fn_all + fn
        out["topics"][topic] = {
            "right": len(right),
            "tagged": len(got),
            "precision": tp / len(got) if got else (1.0 if not right else 0.0),
            "recall": tp / len(right) if right else 1.0,
            "missed": sorted(right - got),
            "wrong": sorted(got - right),
            "tagged_ids": sorted(got),  # kept so a corrected answer key can re-score the same tags
        }
    out["precision"] = tp_all / (tp_all + fp_all) if tp_all + fp_all else 1.0
    out["recall"] = tp_all / (tp_all + fn_all) if tp_all + fn_all else 1.0
    out["complete_topics"] = sum(t["recall"] == 1.0 for t in out["topics"].values())
    return out


def agent_eval(db_url: str, rows: list[Row]) -> dict[str, Any]:
    """Ask the book agent to list every conversation about a topic; score its citations."""
    from tradechat.ask import ask_many

    answers = asyncio.run(ask_many([q for q, _ in AGENT_QUESTIONS], db_url=db_url))
    items = []
    for (q, topic), (ans, meta) in zip(AGENT_QUESTIONS, answers, strict=True):
        right = {r["thread"]["thread_id"] for r in rows if TRUTH[topic](r)}
        cited = set(ans.sources) if ans else set()
        items.append(
            {
                "question": q,
                "right": len(right),
                "cited": len(cited),
                "cited_right": len(cited & right),
                "recall": len(cited & right) / len(right) if right else 1.0,
                "precision": len(cited & right) / len(cited) if cited else 0.0,
                "answer": ans.answer if ans else None,
                "tool_calls": meta.get("tool_calls"),
                "error": meta.get("error"),
            }
        )
    return {"items": items}


def to_md(engine: str, res: dict[str, Any]) -> str:
    """Format the scores as markdown."""
    c = res["coverage"]
    out = [
        f"### Topic tagging eval ({engine})",
        "",
        f"Checked {c['checked']} of {c['conversations']} conversations. "
        f"Overall precision {res['precision']:.0%}, recall {res['recall']:.0%}; "
        f"{res['complete_topics']} of {len(TOPICS)} topics found every right conversation.",
        "",
        "| Topic | right | tagged | precision | recall (completeness) |",
        "|---|---|---|---|---|",
    ]
    for t, s in res["topics"].items():
        out.append(f"| {t} | {s['right']} | {s['tagged']} | {s['precision']:.0%} | {s['recall']:.0%} |")
    if "agent" in res:
        out += ["", "| Agent: list every... | right | cited | of them right | recall |", "|---|---|---|---|---|"]
        for i in res["agent"]["items"]:
            if i["error"]:
                out.append(f"| {i['question']} | {i['right']} | error: {i['error'][:60]} | | |")
            else:
                out.append(
                    f"| {i['question']} | {i['right']} | {i['cited']} | {i['cited_right']} | {i['recall']:.0%} |"
                )
    return "\n".join(out)


def rescore(path: str, rows: list[Row]) -> dict[str, Any]:
    """Re-score a saved result against the current answer key, without tagging again."""
    old = json.loads(Path(path).read_text())
    ids = {r["thread"]["thread_id"] for r in rows}
    out: dict[str, Any] = {"topics": {}}
    tp_all = fp_all = fn_all = 0
    for topic, is_right in TRUTH.items():
        t = old["topics"][topic]
        if "tagged_ids" in t:
            got = set(t["tagged_ids"])
        else:  # older results: tagged = (right under the old key, minus missed) plus wrong
            got = (set(t.get("_old_right", [])) - set(t["missed"])) | set(t["wrong"])
        right = {r["thread"]["thread_id"] for r in rows if is_right(r)} & ids
        tp, fp, fn = len(got & right), len(got - right), len(right - got)
        tp_all, fp_all, fn_all = tp_all + tp, fp_all + fp, fn_all + fn
        out["topics"][topic] = {
            "right": len(right),
            "tagged": len(got),
            "precision": tp / len(got) if got else (1.0 if not right else 0.0),
            "recall": tp / len(right) if right else 1.0,
            "missed": sorted(right - got),
            "wrong": sorted(got - right),
            "tagged_ids": sorted(got),
        }
    out["precision"] = tp_all / (tp_all + fp_all) if tp_all + fp_all else 1.0
    out["recall"] = tp_all / (tp_all + fn_all) if tp_all + fn_all else 1.0
    out["complete_topics"] = sum(t["recall"] == 1.0 for t in out["topics"].values())
    for k in ("coverage", "tagging", "agent"):
        if k in old:
            out[k] = old[k]
    return out


def main() -> None:
    """Tag the test threads in a scratch database and score completeness."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["keywords", "llm"], default="keywords")
    ap.add_argument("--data", default=str(ROOT / "data" / "physical_test.jsonl"))
    ap.add_argument("--limit", type=int, default=0, help="only the first N threads (0 = all)")
    ap.add_argument("--agent", action="store_true", help="also ask the book agent (needs a model key)")
    ap.add_argument("--db", default=None)
    ap.add_argument("--rescore", help="re-score a saved result file against the current answer key")
    a = ap.parse_args()
    rows = [json.loads(line) for line in open(a.data)]
    rows = rows[: a.limit] if a.limit else rows
    if a.rescore:
        res = rescore(a.rescore, rows)
        print(to_md(f"{a.engine}, re-scored", res))
        Path(a.rescore).with_suffix(".rescored.json").write_text(json.dumps(res, indent=2))
        return
    with tempfile.TemporaryDirectory() as tmp:
        url = a.db or f"sqlite:///{tmp}/tagging.db"
        store = TradeStore(url)
        store.reset()
        docs = DocumentStore(store, make_embedder())
        deals = PhysicalStore(store)
        for r in rows:
            thread = Thread.model_validate(r["thread"])
            docs.save_thread(thread)
            truth = PhysicalExtraction(deal=PhysicalDeal.model_validate(r["truth"]))
            deals.record(thread.thread_id, str(thread.trade_date), thread.our_trader, truth, [], False, "truth")
        docs.index()
        ts = TagStore(store)
        stats = tag_documents(store, ts.untagged(), a.engine)
        checked = {r["thread"]["thread_id"] for r in rows} - set(ts.untagged())
        res = score(ts, rows, checked)
        res["coverage"] = ts.coverage()
        res["tagging"] = stats
        if a.agent:
            res["agent"] = agent_eval(url, rows)
    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    (out / f"tagging_{a.engine}.json").write_text(json.dumps(res, indent=2))
    (out / f"tagging_{a.engine}.md").write_text(to_md(a.engine, res))
    print(to_md(a.engine, res))


if __name__ == "__main__":
    main()

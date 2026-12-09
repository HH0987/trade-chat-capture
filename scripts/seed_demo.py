"""Fill a database with a realistic review queue, for demos and for trying the review screen.

Uses the held-out test chats and threads. What was "read" from each comes from one of:
- recorded live-model output (--futures-results / --physical-results: the JSON files a live
  eval run publishes to the eval-results branch, with Gemini's actual extractions and evidence);
- otherwise the offline extractors (rule-based futures baseline, recap-email parser), so the
  script works with no API key.

Clean futures tickets are confirmed automatically, as the pipeline does; anything flagged, and
every physical deal, waits for review. Every source conversation is stored and indexed for search.

    python scripts/seed_demo.py --db sqlite:///data/demo.db
        (add --futures-results F.json --physical-results P.json for recorded model output)
    TRADECHAT_DB_URL=sqlite:///data/demo.db TRADECHAT_AUTH_MODE=none uvicorn api.app:app
    open http://localhost:8000/review/
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradechat.baseline import extract as baseline_extract  # noqa: E402
from tradechat.documents import DocumentStore  # noqa: E402
from tradechat.physical.recap_parser import parse_recap  # noqa: E402
from tradechat.physical.routing import assess  # noqa: E402
from tradechat.physical.schema import DealStatus, PhysicalDeal, PhysicalExtraction, Thread  # noqa: E402
from tradechat.physical.store import PhysicalStore  # noqa: E402
from tradechat.physical.validate import enrich  # noqa: E402
from tradechat.schema import Chat, Status, TradeTicket  # noqa: E402
from tradechat.store import TradeStore  # noqa: E402
from tradechat.tagging import TagStore, tag_documents  # noqa: E402
from tradechat.validate import validate  # noqa: E402


def _recorded(path: str | None, key: str) -> dict[str, dict[str, Any]]:
    if not path:
        return {}
    return {i[key]: i for i in json.loads(Path(path).read_text())["items"] if i.get("pred")}


def seed_futures(store: TradeStore, docs: DocumentStore, results: str | None, limit: int) -> tuple[int, int]:
    """Book futures chats; returns (booked, waiting for review)."""
    recorded = _recorded(results, "chat_id")
    actor = "agent:gemini (recorded run)" if recorded else "baseline"
    booked = waiting = 0
    for line in list(open(ROOT / "data" / "test_set.jsonl"))[:limit]:
        chat = Chat.model_validate(json.loads(line)["chat"])
        if recorded and chat.chat_id not in recorded:
            continue
        docs.save_chat(chat)
        t = TradeTicket.model_validate(recorded[chat.chat_id]["pred"]) if recorded else baseline_extract(chat)
        flags = validate(t)
        tid = store.record_capture(chat.chat_id, chat.trade_date, chat.our_trader, t, flags, actor)
        if tid and t.status == Status.DONE:
            booked += 1
            if flags:
                waiting += 1
            else:
                store.confirm(tid, "middle-office-auto")
    return booked, waiting


def seed_physical(store: TradeStore, docs: DocumentStore, results: str | None, limit: int) -> int:
    """Record physical deals; returns how many were recorded."""
    recorded = _recorded(results, "thread_id")
    ps = PhysicalStore(store)
    n = 0
    for line in list(open(ROOT / "data" / "physical_test.jsonl"))[:limit]:
        thread = Thread.model_validate(json.loads(line)["thread"])
        if recorded and thread.thread_id not in recorded:
            continue
        docs.save_thread(thread)
        if recorded:
            item = recorded[thread.thread_id]
            x = PhysicalExtraction.model_validate({"deal": item["pred"], "evidence": item.get("evidence") or []})
            engine, actor = "agent", "agent:gemini (recorded run)"
        else:
            d = parse_recap(thread)
            x = PhysicalExtraction(deal=enrich(d) if d else PhysicalDeal(status=DealStatus.NOT_AGREED))
            engine, actor = "recap", "recap-parser"
        a = assess(thread, x, engine == "agent", engine)
        did = ps.record(
            thread.thread_id, str(thread.trade_date), thread.our_trader, x, a["details"], a["auto_two"], actor
        )
        n += did is not None
    return n


def main() -> None:
    """Reset the database and load the demo queue."""
    ap = argparse.ArgumentParser(description="Load a demo review queue.")
    ap.add_argument("--db", required=True)
    ap.add_argument("--futures-results")
    ap.add_argument("--physical-results")
    ap.add_argument("--futures", type=int, default=60, help="how many test chats to use")
    ap.add_argument("--physical", type=int, default=40, help="how many test threads to use")
    ap.add_argument("--tag-engine", choices=["keywords", "llm"], default="keywords", help="llm needs a model key")
    a = ap.parse_args()
    store = TradeStore(a.db)
    store.reset()
    docs = DocumentStore(store)
    booked, waiting = seed_futures(store, docs, a.futures_results, a.futures)
    deals = seed_physical(store, docs, a.physical_results, a.physical)
    chunks = docs.index()
    tagged = tag_documents(store, TagStore(store).untagged(), a.tag_engine)
    print(f"futures: {booked} booked, {waiting} waiting for review; physical: {deals} deals")
    print(f"threads tagged by topic ({a.tag_engine}): {tagged['tagged']}")
    print(f"documents indexed for search with {docs.embedder.name}: {chunks} chunks")


if __name__ == "__main__":
    main()

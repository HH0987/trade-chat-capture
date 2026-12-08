"""Source documents and search: chunking, idempotent saves, indexing, hybrid ranking, links."""

import json
import re
from pathlib import Path

import pytest

from tradechat.documents import CHAT_WINDOW, DocumentStore, bm25, chunk_thread, rrf
from tradechat.embeddings import EMBED_DIM, HashEmbedder, normalise
from tradechat.flag_text import FLAG_TEXT
from tradechat.physical.schema import Thread
from tradechat.schema import Chat, TradeTicket
from tradechat.store import TradeStore
from tradechat.validate import Flag

ROOT = Path(__file__).resolve().parent.parent
PHYS = [json.loads(line) for line in open(ROOT / "data" / "physical_test.jsonl")]
FUT = [json.loads(line) for line in open(ROOT / "data" / "test_set.jsonl")]


class RenamedHash(HashEmbedder):
    name = "hash-v2"


@pytest.fixture
def docs(db_url):
    store = TradeStore(db_url)
    store.reset()
    return DocumentStore(store, HashEmbedder())


def long_thread():
    return Thread.model_validate(max(PHYS, key=lambda r: len(r["thread"]["messages"]))["thread"])


def test_thread_chunks_overlap_and_keep_emails_whole():
    t = long_thread()
    chunks = chunk_thread(t, "HALY")
    chats = [m for m in t.messages if m.channel == "chat"]
    emails = [m for m in t.messages if m.channel == "email"]
    assert all(c.startswith("Physical cargo negotiation " + t.thread_id) for c in chunks)
    assert sum("Email from" in c for c in chunks) == len(emails)
    chat_chunks = [c for c in chunks if "Email from" not in c]
    assert all(c.count("\n") <= CHAT_WINDOW for c in chat_chunks)
    for m in chats:  # every chat line lands in at least one chunk
        assert any(f"{m.speaker}: {m.text}" in c for c in chat_chunks)


def test_hash_embeddings_are_unit_length_and_deterministic():
    e = HashEmbedder()
    v1, v2 = e.embed_documents(["Ekofisk FOB Teesside", "Ekofisk FOB Teesside"])
    assert len(v1) == EMBED_DIM and v1 == v2
    assert abs(sum(x * x for x in v1) - 1) < 1e-9
    assert normalise([0.0, 0.0]) == [0.0, 0.0]


def test_rrf_rewards_agreement_and_bm25_needs_a_shared_word():
    assert rrf([["a", "b", "c"], ["c", "x"]])[0] == "c"
    ranked = bm25("berth congested", {"1": "the berth is congested", "2": "berth only", "3": "nothing here"})
    assert ranked == ["1", "2"]


def test_save_is_idempotent_and_changes_replace_chunks(docs):
    t = long_thread()
    docs.save_thread(t)
    assert docs.index() > 0
    docs.save_thread(t)  # same thread again: nothing to re-embed
    assert docs.index() == 0
    changed = t.model_copy(update={"messages": t.messages[:-1]})
    docs.save_thread(changed)
    assert docs.index() > 0  # new chunks need embedding
    assert docs.get(t.thread_id)["messages"][-1] == t.messages[-2].model_dump()


def test_new_embedding_model_reindexes(docs):
    docs.save_thread(long_thread())
    n = docs.index()
    assert DocumentStore(docs.store, RenamedHash()).index() == n
    assert docs.index() == n  # and back again: chunks track which model embedded them


def test_search_filters_modes_and_links_to_the_booked_trade(docs):
    for r in PHYS[:40]:
        docs.save_thread(Thread.model_validate(r["thread"]))
    row = FUT[0]
    chat = Chat.model_validate(row["chat"])
    docs.save_chat(chat)
    docs.store.record_capture(
        chat.chat_id, chat.trade_date, chat.our_trader, TradeTicket.model_validate(row["truth"]), [], "truth"
    )
    docs.index()

    congested = {
        r["thread"]["thread_id"] for r in PHYS[:40] if any("congested" in m["text"] for m in r["thread"]["messages"])
    }
    hits = docs.search("berth congested", k=3, mode="words")
    assert hits and all(h["doc_id"] in congested and h["matched_by"] == ["words"] for h in hits)

    assert all(h["kind"] == "physical_thread" for h in docs.search("Brent", k=5, kind="physical_thread"))
    cp = docs.get(PHYS[0]["thread"]["thread_id"])["counterparty"]
    assert all(h["counterparty"] == cp for h in docs.search("cargo", k=5, counterparty=cp.lower()))

    hit = docs.search(chat.messages[0].text, k=1, kind="futures_chat")[0]
    assert hit["doc_id"] == chat.chat_id
    assert hit["booked"] == {"type": "trade", "id": f"T-{chat.chat_id}", "state": "inferred"}
    assert docs.get(chat.chat_id)["booked"]["id"] == f"T-{chat.chat_id}"
    assert docs.get("nope") is None


def test_every_flag_has_plain_english():
    src = (ROOT / "tradechat/physical/validate.py").read_text() + (ROOT / "tradechat/physical/routing.py").read_text()
    raised = set(re.findall(r'_f\("([A-Z_]+)"', src)) | {"RECAP_UNPARSEABLE", "NO_OUTPUT"} | {f.value for f in Flag}
    assert raised <= set(FLAG_TEXT), raised - set(FLAG_TEXT)

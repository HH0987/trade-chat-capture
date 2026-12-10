"""Topic tagging: verified quotes, coverage reporting, complete lists, re-tagging on change."""

import asyncio
import json
from pathlib import Path

import pytest

from tradechat.documents import DocumentStore
from tradechat.embeddings import HashEmbedder
from tradechat.physical.schema import PhysicalDeal, PhysicalExtraction, Thread
from tradechat.physical.store import PhysicalStore
from tradechat.store import TradeStore
from tradechat.tagging import TOPICS, LLMTagger, TagStore, TopicTag, TopicTags, keyword_tags, tag_documents, verified

ROOT = Path(__file__).resolve().parent.parent
ROWS = [json.loads(line) for line in open(ROOT / "data" / "physical_test.jsonl")]


def thread(i=0):
    return Thread.model_validate(ROWS[i]["thread"])


def congested_row():
    return next(r for r in ROWS if any("congested" in m["text"] for m in r["thread"]["messages"]))


@pytest.fixture
def store(db_url):
    s = TradeStore(db_url)
    s.reset()
    docs = DocumentStore(s, HashEmbedder())
    for r in ROWS[:30]:
        t = Thread.model_validate(r["thread"])
        docs.save_thread(t)
        x = PhysicalExtraction(deal=PhysicalDeal.model_validate(r["truth"]))
        PhysicalStore(s).record(t.thread_id, str(t.trade_date), t.our_trader, x, [], False, "truth")
    return s


def test_tags_need_a_real_quote():
    t = Thread.model_validate(congested_row()["thread"])
    line = next(m.text for m in t.messages if "congested" in m.text)
    tags = TopicTags(
        tags=[
            TopicTag(topic="port_congestion", quote=line.upper()),  # case and spacing don't matter
            TopicTag(topic="demurrage", quote="demurrage at 25k per day"),  # not in the thread: dropped
            TopicTag(topic="freight", quote="ok"),  # too short to prove anything
        ]
    )
    kept, dropped = verified(tags, t)
    assert kept == {"port_congestion": line.upper()}
    assert sorted(dropped) == ["demurrage", "freight"]


def test_keyword_tagger_shows_why_words_are_not_enough():
    # "laycan" is in every thread, so the keyword tagger says every thread changed its laycan.
    assert all("laycan_change" in keyword_tags(Thread.model_validate(r["thread"])) for r in ROWS[:10])


def test_coverage_says_when_a_list_is_incomplete(store):
    ts = TagStore(store)
    assert ts.coverage() == {"conversations": 30, "checked": 0, "complete": False}
    tag_documents(store, ts.untagged()[:10], "keywords")
    assert ts.coverage()["checked"] == 10
    tag_documents(store, ts.untagged(), "keywords")
    assert ts.coverage() == {"conversations": 30, "checked": 30, "complete": True}
    assert ts.untagged() == []


def test_by_topic_is_complete_and_linked_to_deals(store):
    ts = TagStore(store)
    tag_documents(store, ts.untagged(), "keywords")
    want = {
        r["thread"]["thread_id"] for r in ROWS[:30] if any("congested" in m["text"] for m in r["thread"]["messages"])
    }
    got = ts.by_topic("port_congestion")
    assert {c["doc_id"] for c in got["conversations"]} == want and got["count"] == len(want)
    assert all(c["deal_id"] in (None, f"P-{c['doc_id']}") for c in got["conversations"])
    assert set(ts.counts()) == set(TOPICS)
    with pytest.raises(ValueError):
        ts.by_topic("weather")


def test_changed_conversation_is_checked_again(store):
    ts = TagStore(store)
    tag_documents(store, ts.untagged(), "keywords")
    t = thread(0)
    DocumentStore(store).save_thread(t.model_copy(update={"messages": t.messages[:-1]}))
    assert ts.untagged() == [t.thread_id]
    assert ts.tags(t.thread_id) == {}


def test_pydantic_ai_tagger_keeps_only_verified_tags():
    from pydantic_ai.models.test import TestModel

    t = Thread.model_validate(congested_row()["thread"])
    line = next(m.text for m in t.messages if "congested" in m.text)
    model = TestModel(
        custom_output_args={
            "tags": [{"topic": "port_congestion", "quote": line}, {"topic": "freight", "quote": "not in this thread"}]
        }
    )
    tagger = LLMTagger(model)
    assert asyncio.run(tagger.tag(t)) == ({"port_congestion": line}, ["freight"])
    # the agent was given the topic definitions and the thread as the model sees it
    sent = tagger._agent.run_sync(t.render()).all_messages()[0]
    assert "port_congestion" in str(sent) and t.our_trader in str(sent)


def test_pydantic_ai_rejects_answers_that_do_not_fit_the_schema():
    from pydantic_ai.exceptions import UnexpectedModelBehavior
    from pydantic_ai.models.test import TestModel

    tagger = LLMTagger(TestModel(custom_output_args={"tags": [{"topic": "weather", "quote": "sunny"}]}))
    with pytest.raises(UnexpectedModelBehavior):  # not a known topic: retried, then refused
        asyncio.run(tagger.tag(thread(0)))

"""Tag each conversation once, on arrival, with the desk topics it covers.

Search ranks and returns the best few matches, so "list every deal where credit approval
held things up" gets a few examples, not all of them. Tagging turns that question into a
filter: every conversation is read once when it arrives and marked for each topic below,
with the line that shows it. Listing every one is then a lookup, and the answer can say how
many conversations were checked.

Two taggers:
- ``llm``: a Pydantic AI agent, one call per conversation, whose answer must validate as
  ``TopicTags``. Every tag must come with a quote, and a tag whose quote isn't in the
  conversation is dropped, so the model can't invent one.
- ``keywords``: plain word lists. Offline and free, used by tests and as the yardstick: it
  shows what simple matching gets wrong ("open credit" is a payment term, not a credit
  approval; "laycan" is in every thread).

Only physical negotiation threads are tagged; the topics are about cargo deals.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
from collections.abc import Sequence
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel, Field

from . import telemetry
from .documents import documents  # registers the documents tables these refer to
from .physical.schema import Thread
from .physical.store import physical_deals
from .store import TradeStore, _now, meta

log = logging.getLogger("tradechat.tagging")

Topic = Literal[
    "credit_approval", "vessel_approval", "laycan_change", "no_deal", "port_congestion", "freight", "demurrage"
]

# What each topic means. The model is given these exact definitions.
TOPICS: dict[str, str] = {
    "credit_approval": "The deal was made conditional on credit approval, or that approval was given, pending or "
    "refused. Payment security terms on their own (LC, SBLC, open credit) do not count.",
    "vessel_approval": "The deal was conditional on the buyer or seller accepting the vessel, or the vessel "
    "was accepted or rejected.",
    "laycan_change": "After agreeing the deal, the parties changed the loading dates (laycan). A laycan "
    "simply being stated or negotiated before agreement does not count.",
    "no_deal": "The negotiation ended without a firm deal: one side walked away, prices were too far apart, "
    "or a condition failed. A deal still waiting on a condition does not count.",
    "port_congestion": "Someone mentioned congestion, queues or delays at a port, berth or terminal.",
    "freight": "Someone mentioned freight rates or shipping costs.",
    "demurrage": "Demurrage or laytime was discussed.",
}

KEYWORDS: dict[str, tuple[str, ...]] = {
    "credit_approval": ("credit",),
    "vessel_approval": ("vessel",),
    "laycan_change": ("laycan",),
    "no_deal": ("pass", "can't make", "too far apart", "no deal", "walk away"),
    "port_congestion": ("congest", "delay", "queue"),
    "freight": ("freight",),
    "demurrage": ("demurrage", "laytime"),
}

TAG_KINDS = ("physical_thread",)
MIN_QUOTE_CHARS = 4
OUTPUT_RETRIES = 2  # times Pydantic AI may ask the model to fix an answer that doesn't fit TopicTags

document_tags = sa.Table(
    "document_tags",
    meta,
    sa.Column("doc_id", sa.String(60), sa.ForeignKey("documents.doc_id"), primary_key=True),
    sa.Column("topic", sa.String(30), primary_key=True, index=True),
    sa.Column("quote", sa.Text, nullable=False),
)

# One row per conversation that has been checked, whether or not any topic was found: this is
# what lets an answer say "checked 120 of 120".
document_tag_runs = sa.Table(
    "document_tag_runs",
    meta,
    sa.Column("doc_id", sa.String(60), sa.ForeignKey("documents.doc_id"), primary_key=True),
    sa.Column("tagger", sa.String(80), nullable=False),
    sa.Column("tagged_at", sa.DateTime(timezone=True), nullable=False),
)


class TopicTag(BaseModel):
    """One topic found in a conversation, with the line that shows it."""

    topic: Topic
    quote: str = Field(description="Exact words copied from the conversation that show this topic")


class TopicTags(BaseModel):
    """Every topic the conversation covers. Leave the list empty if none apply."""

    tags: list[TopicTag] = Field(default_factory=list)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def verified(tags: TopicTags, thread: Thread) -> tuple[dict[str, str], list[str]]:
    """Keep tags whose quote is really in the thread; return them and the topics dropped."""
    source = _norm(thread.render())
    kept: dict[str, str] = {}
    dropped: list[str] = []
    for t in tags.tags:
        q = _norm(t.quote)
        if len(q) >= MIN_QUOTE_CHARS and q in source:
            kept.setdefault(t.topic, t.quote)
        else:
            dropped.append(t.topic)
    return kept, dropped


def keyword_tags(thread: Thread) -> dict[str, str]:
    """Tag by word lists: the offline yardstick."""
    out: dict[str, str] = {}
    for m in thread.messages:
        text = m.text.lower()
        for topic, words in KEYWORDS.items():
            if topic not in out and any(w in text for w in words):
                out[topic] = m.text
    return out


PROMPT = """You tag a commodity trading negotiation with the topics it covers.
Topics (use only these names, and only when the definition clearly applies):
{topics}

For each topic that applies, copy a short exact quote from the conversation that shows it.
Copy the words exactly as written; don't paraphrase. If no topic applies, return an empty list."""


def pydantic_ai_model(name: str) -> Any:
    """Turn our model name ("google_genai:gemini-...") into a Pydantic AI model."""
    from .mcp_agent import check_model_config

    provider, _, model = name.partition(":")
    if provider != "google_genai":
        return name  # Pydantic AI's own names ("openai:gpt-4o", "anthropic:...") pass straight through
    from pydantic_ai.models.google import GoogleModel
    from pydantic_ai.providers.google import GoogleProvider

    check_model_config(name)  # clear error if the key is missing; maps GEMINI_API_KEY
    return GoogleModel(model, provider=GoogleProvider(api_key=os.environ["GOOGLE_API_KEY"]))


class LLMTagger:
    """Tags a thread with a Pydantic AI agent that must return a valid TopicTags.

    Pydantic AI validates the model's answer against TopicTags and, if it doesn't fit, sends
    the validation error back to the model to correct (up to OUTPUT_RETRIES times). Every call
    first takes a token from the shared rate limiter (Redis when configured), so tagging and
    the LangChain agents draw on the same budget.
    """

    def __init__(self, model: str | Any | None = None):
        from pydantic_ai import Agent
        from pydantic_ai.models.google import GoogleModelSettings

        from .coordination import rate_limiter
        from .settings import settings

        cfg = settings()
        self.name = model if isinstance(model, str) else getattr(model, "model_name", None) or cfg.model
        model_settings = GoogleModelSettings(temperature=0, timeout=cfg.timeout)
        if cfg.thinking_budget is not None:
            model_settings["google_thinking_config"] = {"thinking_budget": cfg.thinking_budget}
        self._agent: Any = Agent(
            pydantic_ai_model(self.name) if model is None or isinstance(model, str) else model,
            output_type=TopicTags,
            instructions=PROMPT.format(topics="\n".join(f"- {k}: {v}" for k, v in TOPICS.items())),
            model_settings=model_settings,
            retries=OUTPUT_RETRIES,
        )
        self._limiter = rate_limiter(self.name, cfg.rpm) if cfg.rpm > 0 else None
        self._max_attempts = cfg.max_retries + 1
        self._wait = cfg.retry_wait

    async def tag(self, thread: Thread) -> tuple[dict[str, str], list[str]]:
        """Return verified tags and the topics whose quotes didn't check out."""
        from .mcp_agent import _is_daily_quota, _is_rate_limit

        for attempt in range(self._max_attempts):
            if self._limiter is not None:
                await self._limiter.aacquire()
            try:
                result = await self._agent.run(thread.render())
                return verified(result.output, thread)
            except Exception as e:
                if not _is_rate_limit(e) or _is_daily_quota(e) or attempt == self._max_attempts - 1:
                    raise
                await asyncio.sleep(self._wait * (attempt + 1))
        raise AssertionError("unreachable")  # pragma: no cover


class TagStore:
    """Writes and reads topic tags, and reports how many conversations have been checked."""

    def __init__(self, store: TradeStore):
        self.engine = store.engine

    def save(self, doc_id: str, tags: dict[str, str], tagger: str) -> None:
        """Replace a conversation's tags and record that it was checked."""
        with self.engine.begin() as cx:
            cx.execute(document_tags.delete().where(document_tags.c.doc_id == doc_id))
            cx.execute(document_tag_runs.delete().where(document_tag_runs.c.doc_id == doc_id))
            if tags:
                cx.execute(
                    document_tags.insert(), [{"doc_id": doc_id, "topic": t, "quote": q} for t, q in tags.items()]
                )
            cx.execute(document_tag_runs.insert().values(doc_id=doc_id, tagger=tagger, tagged_at=_now()))

    def untagged(self, tagger: str | None = None) -> list[str]:
        """Ids of taggable conversations not yet checked (by this tagger, if given)."""
        runs = sa.select(document_tag_runs.c.doc_id)
        if tagger:
            runs = runs.where(document_tag_runs.c.tagger == tagger)
        q = (
            sa.select(documents.c.doc_id)
            .where(documents.c.kind.in_(TAG_KINDS), documents.c.doc_id.not_in(runs))
            .order_by(documents.c.doc_id)
        )
        with self.engine.connect() as cx:
            return list(cx.execute(q).scalars())

    def tags(self, doc_id: str) -> dict[str, str]:
        """Topics found in one conversation, with their quotes."""
        with self.engine.connect() as cx:
            rows = cx.execute(sa.select(document_tags).where(document_tags.c.doc_id == doc_id))
            return {r.topic: r.quote for r in rows}

    def coverage(self, counterparty: str | None = None) -> dict[str, Any]:
        """How many taggable conversations exist and how many have been checked."""
        f: list[sa.ColumnElement[bool]] = [documents.c.kind.in_(TAG_KINDS)]
        if counterparty:
            f.append(documents.c.counterparty == counterparty.upper())
        with self.engine.connect() as cx:
            total = cx.execute(sa.select(sa.func.count()).select_from(documents).where(*f)).scalar_one()
            checked = cx.execute(
                sa.select(sa.func.count())
                .select_from(documents.join(document_tag_runs, document_tag_runs.c.doc_id == documents.c.doc_id))
                .where(*f)
            ).scalar_one()
        return {"conversations": total, "checked": checked, "complete": total == checked}

    def by_topic(self, topic: str, counterparty: str | None = None) -> dict[str, Any]:
        """Every conversation tagged with the topic, with its quote, plus coverage."""
        if topic not in TOPICS:
            raise ValueError(f"unknown topic {topic!r}; topics are {', '.join(TOPICS)}")
        q = (
            sa.select(
                documents.c.doc_id,
                documents.c.trade_date,
                documents.c.counterparty,
                document_tags.c.quote,
                physical_deals.c.deal_id,
                physical_deals.c.state.label("deal_state"),
            )
            .join(document_tags, document_tags.c.doc_id == documents.c.doc_id)
            .outerjoin(physical_deals, physical_deals.c.thread_id == documents.c.doc_id)
            .where(document_tags.c.topic == topic)
            .order_by(documents.c.doc_id)
        )
        if counterparty:
            q = q.where(documents.c.counterparty == counterparty.upper())
        with self.engine.connect() as cx:
            rows = [dict(r._mapping) for r in cx.execute(q)]
        return {
            "topic": topic,
            "definition": TOPICS[topic],
            "count": len(rows),
            "conversations": rows,
            "coverage": self.coverage(counterparty),
        }

    def counts(self) -> dict[str, int]:
        """How many conversations carry each topic."""
        with self.engine.connect() as cx:
            got: dict[str, int] = dict(
                cx.execute(sa.select(document_tags.c.topic, sa.func.count()).group_by(document_tags.c.topic)).all()
            )
        return {t: int(got.get(t, 0)) for t in TOPICS}


def _thread(store: TradeStore, doc_id: str) -> Thread:
    with store.engine.connect() as cx:
        row = cx.execute(sa.select(documents).where(documents.c.doc_id == doc_id)).mappings().one()
    return Thread.model_validate(
        {
            "thread_id": row["doc_id"],
            "trade_date": row["trade_date"],
            "our_trader": row["our_trader"],
            "our_company": row["our_company"] or "",
            "messages": row["messages"],
        }
    )


def tag_documents(
    store: TradeStore, doc_ids: Sequence[str], engine: str = "llm", concurrency: int = 3
) -> dict[str, Any]:
    """Tag the given conversations and save the results. Stops cleanly if the daily quota runs out."""
    with telemetry.span("tag_documents", **{"tradechat.tag.engine": engine, "tradechat.tag.count": len(doc_ids)}) as s:
        stats = _tag_documents(store, doc_ids, engine, concurrency)
        telemetry.set_attributes(s, **{f"tradechat.tag.{k}": v for k, v in stats.items()})
        return stats


def _tag_documents(store: TradeStore, doc_ids: Sequence[str], engine: str, concurrency: int) -> dict[str, Any]:
    from .mcp_agent import _is_daily_quota

    ts = TagStore(store)
    if engine == "keywords":
        for d in doc_ids:
            ts.save(d, keyword_tags(_thread(store, d)), "keywords")
        return {"tagged": len(doc_ids), "failed": 0, "dropped_quotes": 0}

    tagger = LLMTagger()
    stats = {"tagged": 0, "failed": 0, "dropped_quotes": 0, "quota_stop": False}
    sem = asyncio.Semaphore(concurrency)

    async def one(doc_id: str) -> None:
        if stats["quota_stop"]:
            return
        async with sem:
            try:
                kept, dropped = await tagger.tag(_thread(store, doc_id))
            except Exception as e:  # noqa: BLE001  one bad conversation must not stop the batch
                stats["failed"] += 1
                stats["quota_stop"] = stats["quota_stop"] or _is_daily_quota(e)
                log.warning("tagging %s failed: %s", doc_id, str(e)[:200])
                return
        ts.save(doc_id, kept, tagger.name)
        stats["tagged"] += 1
        stats["dropped_quotes"] += len(dropped)

    async def run() -> None:
        await asyncio.gather(*(one(d) for d in doc_ids))

    asyncio.run(run())
    return stats


def main() -> None:
    """Tag every conversation not yet checked, or show topic counts."""
    ap = argparse.ArgumentParser(description="Tag stored conversations by topic.")
    ap.add_argument("cmd", choices=["tag", "counts"])
    ap.add_argument("--engine", choices=["llm", "keywords"], default="llm")
    ap.add_argument("--db", default=None)
    a = ap.parse_args()
    store = TradeStore(a.db) if a.db else TradeStore()
    store.create()
    ts = TagStore(store)
    if a.cmd == "tag":
        print(tag_documents(store, ts.untagged(), a.engine))
    print(ts.counts(), ts.coverage())


if __name__ == "__main__":
    main()

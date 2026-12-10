"""Source documents and search over them (retrieval-augmented generation, RAG).

Every chat and negotiation thread that comes in is kept as it arrived, so a reviewer can read
the original next to what was extracted, and so anyone can search past conversations:
"which deals mentioned demurrage?", "where did Calder push back on price?".

How search works:
1. Chunking. A futures chat is short and stays whole. A physical thread is split into
   overlapping windows of chat messages, and each email (usually the recap) is its own chunk.
   Every chunk starts with a header line (kind, date, traders, counterparty) so it still makes
   sense on its own.
2. Embedding. Each chunk is turned into a 768-number vector (see embeddings.py) and stored next
   to its text. On Postgres the column is a pgvector ``vector(768)`` with an HNSW index; on
   SQLite it is a JSON list, searched in Python (fine for local use, not for production).
3. Hybrid retrieval. A question is matched two ways: by meaning (vector distance) and by exact
   words, ranked with BM25, which weights rare words ("congested", "Geneva") above common ones
   ("deal", "cargo"). On Postgres the full-text index finds the candidate passages and BM25
   ranks them; Postgres's own ts_rank ignores word rarity and ranked much worse in the eval.
   At millions of chunks, a BM25 index (pg_search, OpenSearch) would replace this. Exact words matter here because
   grade names, ports and codes like "WAF" or "2-1-2" are where meaning-only search is weakest.
   The two rankings are merged with reciprocal rank fusion, the standard way to combine
   rankings whose scores aren't comparable.
4. Results are whole documents (best chunk per document), filtered by kind or counterparty,
   each linked to the trade or deal booked from it, so an answer can say what was agreed and
   what state it is in now.

Indexing is separate from saving: ``save_chat`` and ``save_thread`` store the text and chunks
straight away; ``index`` embeds whatever is missing for the current embedding model. A failed
or rate-limited embedding call leaves the document readable and simply unsearchable by meaning
until the next ``python -m tradechat.documents index``.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any, Literal

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

from . import telemetry
from .embeddings import EMBED_DIM, Embedder, make_embedder, tokens
from .physical.schema import Thread
from .physical.store import physical_deals
from .refdata import TRADER_DIRECTORY
from .schema import Chat
from .store import TradeStore, _now, meta, trades

CHAT_WINDOW = 8  # chat messages per physical-thread chunk
CHAT_OVERLAP = 2  # messages repeated between neighbouring chunks, so nothing is cut mid-exchange
RRF_K = 60  # reciprocal rank fusion constant (the value from the original paper)
CANDIDATES_PER_RESULT = 4  # each retriever returns this many chunks per result asked for
MAX_K = 20
SearchMode = Literal["hybrid", "meaning", "words"]
BM25_K1, BM25_B = 1.5, 0.75  # standard BM25 settings
KEYWORD_CANDIDATES = 2000  # Postgres full-text matches passed on to BM25 ranking
MIN_STEM_CHARS = 4  # don't strip a suffix if less than this would be left ("bed" stays "bed")
# Words that carry no meaning for search; Postgres's English config drops the same kind.
STOPWORDS = frozenset(
    "a an and are as at be but by can did do does for from had has have he her his i if in into is it its "
    "me my no not of on or our out over she so than that the their them then there they this to up us was "
    "we were what when where which who whom why will with would you your t s couldn wasn didn don".split()
)
SNIPPET_CHARS = 400


class Embedding(sa.types.TypeDecorator[list[float]]):
    """pgvector ``vector(768)`` on Postgres; a JSON list elsewhere."""

    impl = sa.JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: sa.Dialect) -> sa.types.TypeEngine[Any]:
        """Use the native vector type where pgvector is available."""
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Vector(EMBED_DIM))
        return dialect.type_descriptor(sa.JSON())

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> list[float] | None:
        """Return plain Python floats whichever database it came from."""
        return None if value is None else [float(x) for x in value]


documents = sa.Table(
    "documents",
    meta,
    sa.Column("doc_id", sa.String(60), primary_key=True),  # the chat_id or thread_id
    sa.Column("kind", sa.String(20), nullable=False),  # futures_chat | physical_thread
    sa.Column("trade_date", sa.String(10), nullable=False),
    sa.Column("our_trader", sa.String(40), nullable=False),
    sa.Column("our_company", sa.String(80)),  # physical threads only (migration 0003)
    sa.Column("counterparty", sa.String(10)),  # code resolved from the other trader's handle
    sa.Column("messages", sa.JSON, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

document_chunks = sa.Table(
    "document_chunks",
    meta,
    sa.Column("chunk_id", sa.String(80), primary_key=True),
    sa.Column("doc_id", sa.String(60), sa.ForeignKey("documents.doc_id"), nullable=False, index=True),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("embedding", Embedding()),
    sa.Column("embed_model", sa.String(80)),
)

# Postgres-only indexes: approximate nearest-neighbour on the vectors, full-text on the words.
# Alembic can't honour ddl_if or compare expression indexes, so migrations/env.py skips these
# when checking for drift; migration 0002 creates them by hand.
PG_ONLY_INDEXES = {"ix_chunks_embedding_hnsw", "ix_chunks_fts"}
EXPRESSION_INDEXES = {"ix_chunks_fts"}
sa.Index(
    "ix_chunks_embedding_hnsw",
    document_chunks.c.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
).ddl_if(dialect="postgresql")
sa.Index(
    "ix_chunks_fts",
    sa.func.to_tsvector(sa.literal_column("'english'"), document_chunks.c.text),
    postgresql_using="gin",
).ddl_if(dialect="postgresql")


# ---------------------------------------------------------------- chunking


def _counterparty(handles: set[str], our_trader: str) -> str | None:
    codes = {TRADER_DIRECTORY[h] for h in handles - {our_trader} if h in TRADER_DIRECTORY}
    return codes.pop() if len(codes) == 1 else None


def _header(kind: str, doc_id: str, trade_date: str, our_trader: str, cp: str | None) -> str:
    label = "Futures chat" if kind == "futures_chat" else "Physical cargo negotiation"
    return f"{label} {doc_id} | {trade_date} | our trader {our_trader} | counterparty {cp or 'unknown'}"


def chunk_chat(chat: Chat, cp: str | None) -> list[str]:
    """Return a futures chat as one chunk: they are a few lines long."""
    head = _header("futures_chat", chat.chat_id, chat.trade_date, chat.our_trader, cp)
    return [head + "\n" + "\n".join(f"{m.speaker}: {m.text}" for m in chat.messages)]


def chunk_thread(thread: Thread, cp: str | None) -> list[str]:
    """Split a thread into overlapping chat windows, plus one chunk per email."""
    head = _header("physical_thread", thread.thread_id, str(thread.trade_date), thread.our_trader, cp)
    chunks: list[str] = []
    chat = [m for m in thread.messages if m.channel == "chat"]
    step = CHAT_WINDOW - CHAT_OVERLAP
    for i in range(0, max(len(chat) - CHAT_OVERLAP, 1), step):
        window = chat[i : i + CHAT_WINDOW]
        if window:
            chunks.append(head + "\n" + "\n".join(f"{m.speaker}: {m.text}" for m in window))
    for m in thread.messages:
        if m.channel == "email":
            chunks.append(f"{head}\nEmail from {m.speaker}:\n{m.text}")
    return chunks


# ---------------------------------------------------------------- ranking helpers


def rrf(rankings: Sequence[Sequence[str]], k: int = RRF_K) -> list[str]:
    """Merge ranked lists of ids by reciprocal rank fusion: score = sum of 1 / (k + rank)."""
    score: dict[str, float] = {}
    for ranking in rankings:
        for rank, cid in enumerate(ranking, start=1):
            score[cid] = score.get(cid, 0.0) + 1.0 / (k + rank)
    return sorted(score, key=lambda c: -score[c])


def stem(word: str) -> str:
    """Crude suffix stripping so 'congested', 'congestion' and 'congest' match."""
    for suffix in ("ation", "ion", "ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= MIN_STEM_CHARS:
            return word[: -len(suffix)]
    return word


def bm25(query: str, docs: dict[str, str], n_docs: int | None = None) -> list[str]:
    """Rank texts by BM25 keyword relevance to the query; texts with no query word are left out.

    n_docs is the size of the whole collection when ``docs`` is only the candidates that
    contain a query word (word rarity is measured against the whole collection).
    """
    q = {stem(w) for w in tokens(query) if w not in STOPWORDS}
    toks = {cid: [stem(w) for w in tokens(t) if w not in STOPWORDS] for cid, t in docs.items()}
    if not q or not toks:
        return []
    avg = sum(len(t) for t in toks.values()) / len(toks)
    df = Counter(w for t in toks.values() for w in set(t) & q)
    n = max(n_docs or 0, len(toks))
    scores: dict[str, float] = {}
    for cid, t in toks.items():
        tf = Counter(w for w in t if w in q)
        if not tf:
            continue
        norm = BM25_K1 * (1 - BM25_B + BM25_B * len(t) / avg)
        scores[cid] = sum(
            math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5)) * f * (BM25_K1 + 1) / (f + norm) for w, f in tf.items()
        )
    return sorted(scores, key=lambda c: -scores[c])


# ---------------------------------------------------------------- store


class DocumentStore:
    """Saves source documents, embeds their chunks, and searches them."""

    def __init__(self, store: TradeStore, embedder: Embedder | None = None):
        self.store = store
        self.engine = store.engine
        self._embedder = embedder

    @property
    def embedder(self) -> Embedder:
        """Return the embedder, created on first use so saving never needs an API key."""
        if self._embedder is None:
            self._embedder = make_embedder()
        return self._embedder

    # ---- writes ----
    def _save(self, doc: dict[str, Any], chunks: list[str]) -> str:
        doc_id: str = doc["doc_id"]
        with self.engine.begin() as cx:
            old = cx.execute(sa.select(documents.c.messages).where(documents.c.doc_id == doc_id)).scalar()
            if old == doc["messages"]:
                return doc_id  # same document re-submitted: keep its embeddings
            # A changed conversation loses its old tags too (tagging.py), so it gets re-checked.
            for name in ("document_tags", "document_tag_runs"):
                if name in meta.tables:
                    t = meta.tables[name]
                    cx.execute(t.delete().where(t.c.doc_id == doc_id))
            cx.execute(document_chunks.delete().where(document_chunks.c.doc_id == doc_id))
            cx.execute(documents.delete().where(documents.c.doc_id == doc_id))
            cx.execute(documents.insert().values(**doc, created_at=_now()))
            cx.execute(
                document_chunks.insert(),
                [{"chunk_id": f"{doc_id}#{i}", "doc_id": doc_id, "seq": i, "text": t} for i, t in enumerate(chunks)],
            )
        return doc_id

    def save_chat(self, chat: Chat) -> str:
        """Store a futures chat and its chunk. Re-saving an unchanged chat does nothing."""
        cp = _counterparty({m.speaker for m in chat.messages}, chat.our_trader)
        doc = {
            "doc_id": chat.chat_id,
            "kind": "futures_chat",
            "trade_date": chat.trade_date,
            "our_trader": chat.our_trader,
            "counterparty": cp,
            "messages": [m.model_dump() for m in chat.messages],
        }
        return self._save(doc, chunk_chat(chat, cp))

    def save_thread(self, thread: Thread) -> str:
        """Store a physical negotiation thread and its chunks."""
        cp = _counterparty({m.speaker for m in thread.messages}, thread.our_trader)
        doc = {
            "doc_id": thread.thread_id,
            "kind": "physical_thread",
            "trade_date": str(thread.trade_date),
            "our_trader": thread.our_trader,
            "our_company": thread.our_company,
            "counterparty": cp,
            "messages": [m.model_dump() for m in thread.messages],
        }
        return self._save(doc, chunk_thread(thread, cp))

    def index(self, doc_ids: Sequence[str] | None = None, reembed: bool = False) -> int:
        """Embed chunks not yet embedded with the current model. Returns how many were embedded."""
        name = self.embedder.name
        q = sa.select(document_chunks.c.chunk_id, document_chunks.c.text)
        if not reembed:
            q = q.where(sa.or_(document_chunks.c.embed_model.is_(None), document_chunks.c.embed_model != name))
        if doc_ids is not None:
            q = q.where(document_chunks.c.doc_id.in_(list(doc_ids)))
        with self.engine.connect() as cx:
            todo = cx.execute(q.order_by(document_chunks.c.chunk_id)).all()
        if not todo:
            return 0
        with telemetry.span("document.embed", **{"gen_ai.request.model": name, "tradechat.chunks": len(todo)}):
            vectors = self.embedder.embed_documents([t for _, t in todo])
        with self.engine.begin() as cx:
            for (cid, _), vec in zip(todo, vectors, strict=True):
                cx.execute(
                    document_chunks.update()
                    .where(document_chunks.c.chunk_id == cid)
                    .values(embedding=vec, embed_model=name)
                )
        return len(todo)

    # ---- reads ----
    def get(self, doc_id: str) -> dict[str, Any] | None:
        """Return one document with its messages and the trade or deal booked from it."""
        with self.engine.connect() as cx:
            row = cx.execute(sa.select(documents).where(documents.c.doc_id == doc_id)).mappings().first()
            if row is None:
                return None
            doc = dict(row)
            doc["created_at"] = doc["created_at"].isoformat()
            doc["booked"] = self._links(cx, [doc_id]).get(doc_id)
        return doc

    def _links(self, cx: sa.Connection, doc_ids: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in cx.execute(
            sa.select(trades.c.chat_id, trades.c.trade_id, trades.c.state).where(trades.c.chat_id.in_(doc_ids))
        ):
            out[r.chat_id] = {"type": "trade", "id": r.trade_id, "state": r.state}
        if sa.inspect(cx).has_table("physical_deals"):
            for r in cx.execute(
                sa.select(physical_deals.c.thread_id, physical_deals.c.deal_id, physical_deals.c.state).where(
                    physical_deals.c.thread_id.in_(doc_ids)
                )
            ):
                out[r.thread_id] = {"type": "physical_deal", "id": r.deal_id, "state": r.state}
        return out

    def _filters(self, kind: str | None, counterparty: str | None) -> list[sa.ColumnElement[bool]]:
        f = []
        if kind:
            f.append(documents.c.kind == kind)
        if counterparty:
            f.append(documents.c.counterparty == counterparty.upper())
        return f

    def _vector_ranking(self, cx: sa.Connection, qvec: list[float], f: list[Any], n: int) -> list[str]:
        base = (
            sa.select(document_chunks.c.chunk_id, document_chunks.c.embedding)
            .join(documents, documents.c.doc_id == document_chunks.c.doc_id)
            .where(document_chunks.c.embed_model == self.embedder.name, *f)
        )
        if self.engine.dialect.name == "postgresql":
            dist = sa.literal_column("document_chunks.embedding").op("<=>")(
                sa.cast(sa.literal(json.dumps(qvec)), Vector(EMBED_DIM))
            )
            rows = cx.execute(base.with_only_columns(document_chunks.c.chunk_id).order_by(dist).limit(n))
            return [r.chunk_id for r in rows]
        scored = [(sum(a * b for a, b in zip(qvec, r.embedding)), r.chunk_id) for r in cx.execute(base)]
        return [cid for _, cid in sorted(scored, reverse=True)[:n]]

    def _keyword_ranking(self, cx: sa.Connection, query: str, f: list[Any], n: int) -> list[str]:
        words = [w for w in tokens(query) if re.fullmatch(r"[a-z0-9]+", w) and w not in STOPWORDS]
        if not words:
            return []
        q = (
            sa.select(document_chunks.c.chunk_id, document_chunks.c.text)
            .join(documents, documents.c.doc_id == document_chunks.c.doc_id)
            .where(*f)
        )
        n_docs = None
        if self.engine.dialect.name == "postgresql":
            # The GIN index finds every passage containing a query word; BM25 then ranks them.
            tsv = sa.func.to_tsvector(sa.literal_column("'english'"), document_chunks.c.text)
            tsq = sa.func.to_tsquery(sa.literal_column("'english'"), " | ".join(words))
            q = q.where(tsv.op("@@")(tsq)).order_by(sa.func.ts_rank_cd(tsv, tsq).desc()).limit(KEYWORD_CANDIDATES)
            total = sa.select(sa.func.count()).select_from(
                document_chunks.join(documents, documents.c.doc_id == document_chunks.c.doc_id)
            )
            n_docs = cx.execute(total.where(*f)).scalar_one()
        texts = {r.chunk_id: r.text for r in cx.execute(q)}
        return bm25(query, texts, n_docs)[:n]

    def search(
        self,
        query: str,
        k: int = 5,
        kind: str | None = None,
        counterparty: str | None = None,
        mode: SearchMode = "hybrid",
    ) -> list[dict[str, Any]]:
        """Find the k documents most relevant to the question, best first, with their best passage.

        mode: "hybrid" (default) merges meaning and exact-word matches; "meaning" and "words"
        use one retriever only, for comparison in the retrieval eval.
        """
        with telemetry.span("document.search", **{"tradechat.search.mode": mode, "tradechat.search.k": k}) as s:
            hits = self._search(query, k, kind, counterparty, mode)
            telemetry.set_attributes(s, **{"tradechat.search.results": len(hits)})
            return hits

    def _search(
        self, query: str, k: int, kind: str | None, counterparty: str | None, mode: SearchMode
    ) -> list[dict[str, Any]]:
        k = max(1, min(k, MAX_K))
        f = self._filters(kind, counterparty)
        n = k * CANDIDATES_PER_RESULT
        with self.engine.connect() as cx:
            by_meaning: list[str] = []
            by_words: list[str] = []
            if mode in ("hybrid", "meaning"):
                by_meaning = self._vector_ranking(cx, self.embedder.embed_query(query), f, n)
            if mode in ("hybrid", "words"):
                by_words = self._keyword_ranking(cx, query, f, n)
            ranked = rrf([by_meaning, by_words])
            best: dict[str, str] = {}  # doc_id -> its highest-ranked chunk
            for cid in ranked:
                best.setdefault(cid.rsplit("#", 1)[0], cid)
                if len(best) == k:
                    break
            if not best:
                return []
            chunk_text: dict[str, str] = dict(
                cx.execute(
                    sa.select(document_chunks.c.chunk_id, document_chunks.c.text).where(
                        document_chunks.c.chunk_id.in_(list(best.values()))
                    )
                ).all()
            )
            meta_rows = {
                r.doc_id: r for r in cx.execute(sa.select(documents).where(documents.c.doc_id.in_(list(best))))
            }
            links = self._links(cx, list(best))
        meaning_rank = {c: i for i, c in enumerate(by_meaning, 1)}
        word_rank = {c: i for i, c in enumerate(by_words, 1)}
        out = []
        for doc_id, cid in best.items():
            d = meta_rows[doc_id]
            passage = chunk_text[cid].split("\n", 1)[-1]
            out.append(
                {
                    "doc_id": doc_id,
                    "kind": d.kind,
                    "trade_date": d.trade_date,
                    "our_trader": d.our_trader,
                    "counterparty": d.counterparty,
                    "passage": passage[:SNIPPET_CHARS],
                    "matched_by": [m for m, r in (("meaning", meaning_rank), ("words", word_rank)) if cid in r],
                    "booked": links.get(doc_id),
                }
            )
        return out


# ---------------------------------------------------------------- command line


def load_files(store: TradeStore, futures: str | None, physical: str | None) -> int:
    """Save every chat and thread from eval-format JSONL files. Returns how many were saved."""
    docs = DocumentStore(store)
    n = 0
    if futures:
        with open(futures) as fh:
            for line in fh:
                docs.save_chat(Chat.model_validate(json.loads(line)["chat"]))
                n += 1
    if physical:
        with open(physical) as fh:
            for line in fh:
                docs.save_thread(Thread.model_validate(json.loads(line)["thread"]))
                n += 1
    return n


def main() -> None:
    """Load documents from files, embed what is missing, or run a search."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ld = sub.add_parser("load", help="save chats/threads from JSONL files")
    ld.add_argument("--futures")
    ld.add_argument("--physical")
    ix = sub.add_parser("index", help="embed chunks that are not yet embedded")
    ix.add_argument("--reembed", action="store_true")
    se = sub.add_parser("search", help="search the documents")
    se.add_argument("query")
    se.add_argument("-k", type=int, default=5)
    se.add_argument("--kind")
    se.add_argument("--counterparty")
    ap.add_argument("--db", default=None)
    a = ap.parse_args()
    store = TradeStore(a.db) if a.db else TradeStore()
    store.create()
    if a.cmd == "load":
        print(f"saved {load_files(store, a.futures, a.physical)} documents")
    elif a.cmd == "index":
        print(f"embedded {DocumentStore(store).index(reembed=a.reembed)} chunks")
    else:
        for r in DocumentStore(store).search(a.query, a.k, a.kind, a.counterparty):
            print(json.dumps(r, indent=2))


if __name__ == "__main__":
    main()

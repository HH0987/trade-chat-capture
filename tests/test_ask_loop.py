"""The Q&A agent with a scripted model: it calls the real book tools in-process, then answers."""

import asyncio
import json
from pathlib import Path

from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from tradechat.ask import BookAgent
from tradechat.pipeline import build_book
from tradechat.schema import TradeTicket
from tradechat.store import TradeStore

ROOT = Path(__file__).resolve().parent.parent


def scripted(tool: str, args: dict, answer):
    """A model that calls `tool` once, then answers with answer(tool_result) via the output tool."""

    def respond(messages, info):
        returns = [p for m in messages for p in getattr(m, "parts", []) if isinstance(p, ToolReturnPart)]
        if not returns:
            return ModelResponse(parts=[ToolCallPart(tool, args)])
        out_tool = info.output_tools[0].name
        return ModelResponse(parts=[ToolCallPart(out_tool, answer(returns[-1].content))])

    return FunctionModel(respond)


def test_ask_agent_reads_book_with_in_process_tools(tmp_path):
    url = f"sqlite:///{tmp_path}/book.db"
    rows = [json.loads(line) for line in open(ROOT / "data" / "test_set.jsonl")]
    s = TradeStore(url)
    build_book(s, rows, [TradeTicket.model_validate(r["truth"]) for r in rows], "truth")
    expected = len(s.trades(("inferred",)))

    model = scripted(
        "list_trades",
        {"state": "inferred"},
        lambda r: {"answer": f"{r['count']} unconfirmed", "value": r["count"], "unit": "trades"},
    )
    ans, meta = asyncio.run(BookAgent(db_url=url, model=model).ask("how many unconfirmed?"))
    assert meta["tool_calls"] == ["list_trades"] and meta["model_calls"] == 2
    assert ans.value == expected > 0


def test_ask_agent_searches_documents(tmp_path, monkeypatch):
    from tradechat.documents import DocumentStore
    from tradechat.physical.schema import Thread

    monkeypatch.setenv("TRADECHAT_EMBED_MODEL", "hash")
    url = f"sqlite:///{tmp_path}/book.db"
    s = TradeStore(url)
    s.reset()
    docs = DocumentStore(s)
    rows = [json.loads(line) for line in open(ROOT / "data" / "physical_test.jsonl")][:30]
    for r in rows:
        docs.save_thread(Thread.model_validate(r["thread"]))
    docs.index()
    congested = {
        r["thread"]["thread_id"] for r in rows if any("congested" in m["text"] for m in r["thread"]["messages"])
    }

    model = scripted(
        "search_documents",
        {"query": "berth congested", "k": 3},
        lambda r: {"answer": "found them", "sources": [h["doc_id"] for h in r["results"]]},
    )
    ans, meta = asyncio.run(BookAgent(db_url=url, model=model).ask("who said the berth was congested?"))
    assert meta["tool_calls"] == ["search_documents"]
    assert ans.sources and set(ans.sources) <= congested

"""Q&A agent graph + real desk-book MCP server, with a scripted model in place of the LLM."""

import asyncio
import json
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from tradechat.ask import SYSTEM_PROMPT, BookAgent, BookAnswer
from tradechat.pipeline import build_book
from tradechat.schema import TradeTicket
from tradechat.store import TradeStore

ROOT = Path(__file__).resolve().parent.parent


class Scripted(BaseChatModel):
    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_msgs:
            msg = AIMessage(content="", tool_calls=[{"name": "list_trades", "args": {"state": "inferred"}, "id": "a"}])
        else:
            c = tool_msgs[-1].content
            n = json.loads(c if isinstance(c, str) else c[0]["text"])["count"]
            msg = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "BookAnswer",
                        "id": "b",
                        "args": {"answer": f"{n} unconfirmed", "value": n, "unit": "trades"},
                    }
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_ask_agent_reads_book_through_mcp(tmp_path):
    url = f"sqlite:///{tmp_path}/book.db"
    rows = [json.loads(line) for line in open(ROOT / "data" / "test_set.jsonl")]
    s = TradeStore(url)
    build_book(s, rows, [TradeTicket.model_validate(r["truth"]) for r in rows], "truth")
    expected = len(s.trades(("inferred",)))

    class ScriptedBookAgent(BookAgent):
        def build(self, tools):
            return create_agent(Scripted(), tools, system_prompt=SYSTEM_PROMPT, response_format=BookAnswer)

    ans, meta = asyncio.run(ScriptedBookAgent(db_url=url).ask("how many unconfirmed?"))
    assert meta["tool_calls"] == ["list_trades", "BookAnswer"]
    assert ans.value == expected > 0


class ScriptedSearch(BaseChatModel):
    """Calls search_documents, then answers citing the documents it got back."""

    @property
    def _llm_type(self):
        return "scripted-search"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_msgs:
            call = {"name": "search_documents", "args": {"query": "berth congested", "k": 3}, "id": "s"}
        else:
            c = tool_msgs[-1].content
            hits = json.loads(c if isinstance(c, str) else c[0]["text"])["results"]
            args = {"answer": "found them", "sources": [h["doc_id"] for h in hits]}
            call = {"name": "BookAnswer", "id": "b", "args": args}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call]))])


def test_ask_agent_searches_documents_through_mcp(tmp_path, monkeypatch):
    from tradechat.documents import DocumentStore
    from tradechat.physical.schema import Thread

    monkeypatch.setenv("TRADECHAT_EMBED_MODEL", "hash")  # the MCP subprocess inherits this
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

    class Agent(BookAgent):
        def build(self, tools):
            return create_agent(ScriptedSearch(), tools, system_prompt=SYSTEM_PROMPT, response_format=BookAnswer)

    ans, meta = asyncio.run(Agent(db_url=url).ask("who said the berth was congested?"))
    assert meta["tool_calls"] == ["search_documents", "BookAnswer"]
    assert ans.sources and set(ans.sources) <= congested

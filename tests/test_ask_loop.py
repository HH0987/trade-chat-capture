"""Q&A agent graph + real desk-book MCP server, with a scripted model in place of the LLM."""
import asyncio
import json
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from tradechat.ask import SYSTEM_PROMPT, BookAnswer, book_client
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
            msg = AIMessage(content="", tool_calls=[{"name": "BookAnswer", "id": "b",
                                                     "args": {"answer": f"{n} unconfirmed", "value": n, "unit": "trades"}}])
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_ask_agent_reads_book_through_mcp(tmp_path):
    url = f"sqlite:///{tmp_path}/book.db"
    rows = [json.loads(l) for l in open(ROOT / "data" / "test_set.jsonl")]
    s = TradeStore(url)
    build_book(s, rows, [TradeTicket.model_validate(r["truth"]) for r in rows], "truth")
    expected = len(s.trades(("inferred",)))

    async def run():
        tools = await book_client(url).get_tools()
        agent = create_agent(Scripted(), tools, system_prompt=SYSTEM_PROMPT, response_format=BookAnswer)
        return await agent.ainvoke({"messages": [{"role": "user", "content": "how many unconfirmed?"}]})

    ans = asyncio.run(run())["structured_response"]
    assert ans.value == expected > 0

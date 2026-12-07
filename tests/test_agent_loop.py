"""Runs the real agent graph and real MCP tools with a scripted model in place of the LLM.

This checks the wiring (tool calls go through MCP, structured output comes back as a
TradeTicket) without an API key. It says nothing about extraction quality; the eval does that.
"""

import asyncio
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from tradechat.agent import SYSTEM_PROMPT, TicketAgent
from tradechat.schema import Chat, Message, TradeTicket

SEEN_TOOL_RESULTS: list = []


class ScriptedModel(BaseChatModel):
    """Calls lookup_counterparty, then returns the ticket via the structured-output tool."""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs: Any):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_msgs:
            msg = AIMessage(
                content="", tool_calls=[{"name": "lookup_counterparty", "args": {"handle": "lucia.calder"}, "id": "c1"}]
            )
        else:
            SEEN_TOOL_RESULTS.append(tool_msgs[-1].content)
            msg = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "TradeTicket",
                        "id": "c2",
                        "args": {
                            "status": "done",
                            "side": "sell",
                            "product": "BRENT",
                            "structure": "outright",
                            "tenor": "JAN27",
                            "volume_lots": 30,
                            "price": 72.31,
                            "counterparty_trader": "lucia.calder",
                            "counterparty": "CALD",
                        },
                    }
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=msg)])


class ScriptedTicketAgent(TicketAgent):
    def build(self, tools):
        return create_agent(ScriptedModel(), tools, system_prompt=SYSTEM_PROMPT, response_format=TradeTicket)


def test_agent_loop_with_mcp_tools():
    chat = Chat(
        chat_id="x",
        trade_date="2026-12-04",
        our_trader="jfox",
        messages=[Message(ts="08:00:00", speaker="lucia.calder", text="hi")],
    )

    async def run():
        async with ScriptedTicketAgent() as agent:  # one MCP session for both chats
            return [await agent.extract(chat) for _ in range(2)]

    (t, meta), _ = asyncio.run(run())
    assert isinstance(t, TradeTicket) and t.counterparty == "CALD" and t.price == 72.31
    assert meta["tool_calls"] == ["lookup_counterparty", "TradeTicket"]
    assert "CALD" in str(SEEN_TOOL_RESULTS[0])  # the MCP server answered the lookup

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

from tradechat.agent import SYSTEM_PROMPT, mcp_client
from tradechat.schema import TradeTicket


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
            msg = AIMessage(content="", tool_calls=[
                {"name": "lookup_counterparty", "args": {"handle": "lucia.calder"}, "id": "c1"}])
        else:
            SEEN_TOOL_RESULTS.append(tool_msgs[-1].content)
            msg = AIMessage(content="", tool_calls=[{"name": "TradeTicket", "id": "c2", "args": {
                "status": "done", "side": "sell", "product": "BRENT", "structure": "outright",
                "tenor": "JAN27", "volume_lots": 30, "price": 72.31,
                "counterparty_trader": "lucia.calder", "counterparty": "CALD"}}])
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_agent_loop_with_mcp_tools():
    async def run():
        tools = await mcp_client().get_tools()
        agent = create_agent(ScriptedModel(), tools, system_prompt=SYSTEM_PROMPT, response_format=TradeTicket)
        return await agent.ainvoke({"messages": [{"role": "user", "content": "chat goes here"}]})

    result = asyncio.run(run())
    t = result["structured_response"]
    assert isinstance(t, TradeTicket) and t.counterparty == "CALD" and t.price == 72.31
    assert "CALD" in str(SEEN_TOOL_RESULTS[0])  # the MCP server answered the lookup

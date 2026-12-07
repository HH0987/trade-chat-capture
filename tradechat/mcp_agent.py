"""Shared plumbing for agents that get their tools from one MCP server.

The MCP adapter's default starts a new server process for every tool call (measured at
~0.6s per call here). This class opens one session and reuses it for every call in a run:

    async with TicketAgent() as agent:          # one MCP server process for the whole batch
        tickets = [await agent.extract(c) for c in chats]

Calling extract()/ask() outside `async with` still works: it opens a session for that one
request (one process per request rather than per tool call), which suits a web handler.
"""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = os.environ.get("TRADECHAT_MODEL", "anthropic:claude-sonnet-5-5")


def stdio_client(name: str, module: str, extra_env: dict | None = None) -> MultiServerMCPClient:
    return MultiServerMCPClient({
        name: {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", module],
            "cwd": str(ROOT),
            "env": {**os.environ, "PYTHONPATH": str(ROOT), **(extra_env or {})},
        }
    })


class MCPAgent:
    server_name: str
    system_prompt: str
    response_format: type

    def __init__(self, model: str = DEFAULT_MODEL):
        self.model_name = model
        self._stack: AsyncExitStack | None = None
        self._agent = None

    def client(self) -> MultiServerMCPClient:
        raise NotImplementedError

    def build(self, tools):
        """Make the agent graph. Override to swap in a different model (tests use a scripted one)."""
        llm = init_chat_model(self.model_name, temperature=0)
        return create_agent(llm, tools, system_prompt=self.system_prompt, response_format=self.response_format)

    async def __aenter__(self):
        self._stack = AsyncExitStack()
        session = await self._stack.enter_async_context(self.client().session(self.server_name))
        self._agent = self.build(await load_mcp_tools(session))
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()
        self._stack, self._agent = None, None

    async def run(self, content: str) -> tuple[object, list[str]]:
        if self._agent is None:
            async with self:
                return await self.run(content)
        res = await self._agent.ainvoke({"messages": [{"role": "user", "content": content}]})
        calls = [tc["name"] for m in res["messages"] for tc in (getattr(m, "tool_calls", None) or [])]
        return res["structured_response"], calls


async def run_many(agent: MCPAgent, contents: list[str], concurrency: int = 4):
    """Run a batch over one shared MCP session. A failed item returns (None, [error])."""
    sem = asyncio.Semaphore(concurrency)

    async def one(c):
        async with sem:
            try:
                return await agent.run(c)
            except Exception as e:
                return None, [f"error: {type(e).__name__}: {e}"]

    async with agent:
        return await asyncio.gather(*(one(c) for c in contents))

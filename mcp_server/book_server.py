"""MCP server for questions about the trade book, for outside clients such as Claude Desktop.

It publishes the same read-only tools the in-process Q&A agent uses (tradechat.book_tools).

    TRADECHAT_DB_URL=postgresql+psycopg://... python -m mcp_server.book_server
"""

from __future__ import annotations

import argparse

from mcp.server.fastmcp import FastMCP

from tradechat.book_tools import BookTools
from tradechat.store import DEFAULT_URL

mcp = FastMCP("desk-book")
for _tool in BookTools(DEFAULT_URL).tools():
    mcp.add_tool(_tool)


def main() -> None:
    """Serve the read-only book tools over stdio (default) or HTTP."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    mcp.run(transport=ap.parse_args().transport)


if __name__ == "__main__":
    main()

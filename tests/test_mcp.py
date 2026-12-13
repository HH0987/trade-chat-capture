"""The book's read-only tools, and the MCP server that publishes them to outside clients."""

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_book_server_publishes_the_tools_over_mcp(tmp_path):
    """Start the real server over stdio, as Claude Desktop would, list its tools and call one."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from tradechat.store import TradeStore

    url = f"sqlite:///{tmp_path}/m.db"
    TradeStore(url).reset()
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.book_server"],
        cwd=str(ROOT),
        env={**os.environ, "PYTHONPATH": str(ROOT), "TRADECHAT_DB_URL": url},
    )

    async def run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            res = await session.call_tool("list_trades", {})
            return names, json.loads(res.content[0].text)

    names, trades = asyncio.run(run())
    assert {"get_positions", "list_trades", "list_physical_deals", "search_documents", "list_by_topic"} <= names
    assert trades["count"] == 0


def test_book_tools_give_counts_and_physical_deal_status(tmp_path):
    import json
    from pathlib import Path

    from tradechat.book_tools import BookTools
    from tradechat.physical.schema import PhysicalDeal, PhysicalExtraction
    from tradechat.physical.store import PhysicalStore
    from tradechat.store import TradeStore

    s = TradeStore(f"sqlite:///{tmp_path}/b.db")
    s.reset()
    rows = [json.loads(line) for line in open(Path(__file__).parent.parent / "data" / "physical_test.jsonl")]
    for r in rows:
        x = PhysicalExtraction(deal=PhysicalDeal.model_validate(r["truth"]))
        PhysicalStore(s).record(r["thread"]["thread_id"], "2026-12-04", r["thread"]["our_trader"], x, [], False, "t")
    tools = BookTools(store=s)

    subject = tools.list_physical_deals(deal_status="subject")
    expected = {r["thread"]["thread_id"] for r in rows if r["truth"]["status"] == "subject"}
    assert subject["count"] == len(expected) == len(subject["deals"])
    assert {d["thread_id"] for d in subject["deals"]} == expected
    assert subject["count_by_deal_status"] == {"subject": len(expected)}
    assert tools.list_trades()["count_by_state"] == {}


def test_list_by_topic_tool_reports_coverage(tmp_path):
    import json
    from pathlib import Path

    from tradechat.book_tools import BookTools
    from tradechat.documents import DocumentStore
    from tradechat.embeddings import HashEmbedder
    from tradechat.physical.schema import Thread
    from tradechat.store import TradeStore
    from tradechat.tagging import TagStore, tag_documents

    s = TradeStore(f"sqlite:///{tmp_path}/t.db")
    s.reset()
    rows = [json.loads(line) for line in open(Path(__file__).parent.parent / "data" / "physical_test.jsonl")][:20]
    for r in rows:
        DocumentStore(s, HashEmbedder()).save_thread(Thread.model_validate(r["thread"]))
    tag_documents(s, TagStore(s).untagged()[:15], "keywords")
    tools = BookTools(store=s)

    res = tools.list_by_topic("freight")
    assert res["coverage"] == {"conversations": 20, "checked": 15, "complete": False}
    assert "error" in tools.list_by_topic("weather")

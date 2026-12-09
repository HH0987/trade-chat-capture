"""Starts the real MCP server over stdio and calls its tools through the LangChain adapter."""

import asyncio
import json

from tradechat.agent import mcp_client


def _call(tools, name, args):
    tool = next(t for t in tools if t.name == name)
    out = asyncio.run(tool.ainvoke(args))
    # The adapter returns MCP content blocks; pull the JSON text out.
    if isinstance(out, list):
        out = out[0]["text"] if isinstance(out[0], dict) else out[0]
    return json.loads(out) if isinstance(out, str) else out


def test_mcp_tools_end_to_end():
    tools = asyncio.run(mcp_client().get_tools())
    names = {t.name for t in tools}
    assert names == {
        "lookup_counterparty",
        "get_contract_spec",
        "get_forward_curve",
        "normalise_tenor",
        "normalise_product",
        "our_side",
        "check_ticket",
    }
    assert _call(tools, "normalise_product", {"text": "cl"})["product"] == "WTI"
    assert _call(tools, "normalise_product", {"text": "Henry"})["product"] == "HH"
    # Counterparty says "yours": they sell, so we buy. The two errors seen in live run 5.
    side = _call(tools, "our_side", {"taker_handle": "s.okafor", "taker_word": "yours", "our_trader": "jfox"})
    assert side["side"] == "buy"
    assert (
        _call(tools, "our_side", {"taker_handle": "jfox", "taker_word": "mine", "our_trader": "jfox"})["side"] == "buy"
    )
    assert (
        _call(tools, "our_side", {"taker_handle": "jfox", "taker_word": "hit", "our_trader": "jfox"})["side"] == "sell"
    )
    assert "error" in _call(tools, "our_side", {"taker_handle": "x", "taker_word": "done", "our_trader": "jfox"})

    assert _call(tools, "lookup_counterparty", {"handle": "lucia.calder"})["code"] == "CALD"
    assert _call(tools, "lookup_counterparty", {"handle": "who_dis"})["found"] is False
    assert _call(tools, "get_contract_spec", {"product": "gasoil"})["lot_size"] == 100
    assert _call(tools, "normalise_tenor", {"text": "H7/J7"})["tenor"] == "MAR27/APR27"
    assert abs(_call(tools, "get_forward_curve", {"product": "BRENT", "tenor": "JAN27"})["price"] - 72.40) < 1e-9

    res = _call(
        tools,
        "check_ticket",
        {
            "ticket": {
                "status": "done",
                "side": "buy",
                "product": "BRENT",
                "structure": "outright",
                "tenor": "JAN27",
                "volume_lots": 10,
                "price": 79.0,
                "counterparty_trader": "m.novak_ost",
                "counterparty": "OSTR",
            }
        },
    )
    assert {f["flag"] for f in res["flags"]} == {"OFF_MARKET", "COUNTERPARTY_SUSPENDED"}


def test_book_tools_give_counts_and_physical_deal_status(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from mcp_server import book_server
    from tradechat.physical.schema import PhysicalDeal, PhysicalExtraction
    from tradechat.physical.store import PhysicalStore
    from tradechat.store import TradeStore

    s = TradeStore(f"sqlite:///{tmp_path}/b.db")
    s.reset()
    rows = [json.loads(line) for line in open(Path(__file__).parent.parent / "data" / "physical_test.jsonl")]
    for r in rows:
        x = PhysicalExtraction(deal=PhysicalDeal.model_validate(r["truth"]))
        PhysicalStore(s).record(r["thread"]["thread_id"], "2026-12-04", r["thread"]["our_trader"], x, [], False, "t")
    monkeypatch.setattr(book_server, "store", lambda: s)

    subject = book_server.list_physical_deals(deal_status="subject")
    expected = {r["thread"]["thread_id"] for r in rows if r["truth"]["status"] == "subject"}
    assert subject["count"] == len(expected) == len(subject["deals"])
    assert {d["thread_id"] for d in subject["deals"]} == expected
    assert subject["count_by_deal_status"] == {"subject": len(expected)}
    assert book_server.list_trades()["count_by_state"] == {}


def test_list_by_topic_tool_reports_coverage(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from mcp_server import book_server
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
    monkeypatch.setattr(book_server, "store", lambda: s)

    res = book_server.list_by_topic("freight")
    assert res["coverage"] == {"conversations": 20, "checked": 15, "complete": False}
    assert "error" in book_server.list_by_topic("weather")

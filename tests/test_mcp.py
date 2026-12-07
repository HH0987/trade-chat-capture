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

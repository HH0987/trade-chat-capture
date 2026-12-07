"""MCP server exposing desk reference data and market data to any MCP client.

Tools:
  lookup_counterparty  chat handle -> counterparty code, legal name, credit status
  get_contract_spec    product -> lot size, units, tick size, conversion hints
  get_forward_curve    product (+ optional tenor or spread) -> curve prices as of the trade date
  normalise_tenor      trader shorthand (H7, Mar, mar27/apr27) -> canonical tenor
  check_ticket         a draft ticket -> deterministic validation flags

Run over stdio (default, for the LangChain agent or Claude Desktop):
    python -m mcp_server.server
or over HTTP:
    python -m mcp_server.server --transport streamable-http
"""
from __future__ import annotations

import argparse

from mcp.server.fastmcp import FastMCP

from tradechat.baseline import find_tenor
from tradechat.refdata import (
    CONTRACT_SPECS, COUNTERPARTIES, FORWARD_CURVES, TRADE_DATE, TRADER_DIRECTORY, curve_price,
)
from tradechat.schema import TradeTicket
from tradechat.validate import validate

mcp = FastMCP("desk-refdata")


@mcp.tool()
def lookup_counterparty(handle: str) -> dict:
    """Resolve a chat handle to the counterparty it trades for.

    Returns found=False if the handle is not in the trader directory; do not guess a code.
    """
    code = TRADER_DIRECTORY.get(handle.strip())
    if code is None:
        return {"handle": handle, "found": False}
    cp = COUNTERPARTIES[code]
    return {"handle": handle, "found": True, "code": code, "name": cp["name"], "status": cp["status"]}


@mcp.tool()
def get_contract_spec(product: str) -> dict:
    """Contract details for BRENT, WTI, GASOIL, TTF or HH: lot size, units and tick size.

    Volume conversions: Brent/WTI 1 lot = 1,000 bbl, so "50kb" = 50 lots.
    Gasoil 1 lot = 100 mt, so "5kt" = 5,000 mt = 50 lots. TTF 1 lot = 1 MW.
    """
    spec = CONTRACT_SPECS.get(product.upper())
    if spec is None:
        return {"error": f"unknown product {product!r}", "valid": sorted(CONTRACT_SPECS)}
    keep = ("name", "unit", "lot_size", "lot_unit", "tick")
    return {"product": product.upper(), **{k: spec[k] for k in keep}}


@mcp.tool()
def get_forward_curve(product: str, tenor: str | None = None) -> dict:
    """Forward curve for a product as of the trade date.

    With tenor (e.g. MAR27 or a spread MAR27/APR27), returns that point; spreads are
    first leg minus second leg. Without tenor, returns the whole curve.
    """
    p = product.upper()
    if p not in FORWARD_CURVES:
        return {"error": f"unknown product {product!r}"}
    if tenor is None:
        return {"product": p, "as_of": TRADE_DATE, "curve": FORWARD_CURVES[p]}
    px = curve_price(p, tenor.upper())
    if px is None:
        return {"error": f"tenor {tenor!r} not on curve", "valid_tenors": list(FORWARD_CURVES[p])}
    return {"product": p, "as_of": TRADE_DATE, "tenor": tenor.upper(), "price": px}


@mcp.tool()
def normalise_tenor(text: str) -> dict:
    """Convert trader shorthand to a canonical tenor.

    Handles month names (Mar, mar27, Mar-27), exchange month codes (H7 = MAR27) and
    spreads (H7/J7, Mar-Apr). Month names without a year are taken as the next one on
    the curve (2027 for chats dated December 2026).
    """
    found = find_tenor(text)
    if not found:
        return {"input": text, "found": False}
    tenor, is_spread = found
    return {"input": text, "found": True, "tenor": tenor, "structure": "spread" if is_spread else "outright"}


@mcp.tool()
def check_ticket(ticket: dict) -> dict:
    """Run the desk's deterministic checks on a draft ticket.

    Fields: status, side, product, structure, tenor, volume_lots, price,
    counterparty_trader, counterparty. Returns any flags (off-market price, off-tick,
    unknown or suspended counterparty, invalid tenor, missing fields). Flags are for a
    human to review; still report the price and size that were actually agreed.
    """
    t = TradeTicket.model_validate(ticket)
    return {"flags": validate(t)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    a = ap.parse_args()
    mcp.run(transport=a.transport)


if __name__ == "__main__":
    main()

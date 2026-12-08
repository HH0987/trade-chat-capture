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
from typing import Any

from mcp.server.fastmcp import FastMCP

from tradechat.baseline import find_tenor
from tradechat.refdata import (
    CONTRACT_SPECS,
    COUNTERPARTIES,
    FORWARD_CURVES,
    PRODUCT_ALIASES,
    TRADE_DATE,
    TRADER_DIRECTORY,
    curve_price,
)
from tradechat.schema import TradeTicket
from tradechat.validate import validate

mcp = FastMCP("desk-refdata")


@mcp.tool()
def lookup_counterparty(handle: str) -> dict[str, Any]:
    """Resolve a chat handle to the counterparty it trades for.

    Returns found=False if the handle is not in the trader directory; do not guess a code.
    """
    code = TRADER_DIRECTORY.get(handle.strip())
    if code is None:
        return {"handle": handle, "found": False}
    cp = COUNTERPARTIES[code]
    return {"handle": handle, "found": True, "code": code, "name": cp["name"], "status": cp["status"]}


@mcp.tool()
def get_contract_spec(product: str) -> dict[str, Any]:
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
def get_forward_curve(product: str, tenor: str | None = None) -> dict[str, Any]:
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
def normalise_tenor(text: str) -> dict[str, Any]:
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


BUY_WORDS = {"mine", "lift", "lifted", "pay", "buy", "bought"}
SELL_WORDS = {"yours", "hit", "sell", "sold"}


@mcp.tool()
def normalise_product(text: str) -> dict[str, Any]:
    """Trader's product word -> product code.

    E.g. 'cl' and 'wti' -> WTI; 'b', 'brt', 'ice b' -> BRENT;
    'go', 'lsgo' -> GASOIL; 'henry', 'ng', 'hh' -> HH; 'ttf', 'dutch gas' -> TTF.
    """
    t = text.strip().lower()
    for prod, aliases in PRODUCT_ALIASES.items():
        if t == prod.lower() or t in aliases:
            return {"input": text, "found": True, "product": prod}
    return {"input": text, "found": False, "valid": sorted(PRODUCT_ALIASES)}


@mcp.tool()
def our_side(taker_handle: str, taker_word: str, our_trader: str) -> dict[str, Any]:
    """Work out OUR side from the message that took the price.

    taker_handle: who sent the taking message. taker_word: the word they used (mine, yours,
    lift, hit, pay, sell...). our_trader: our desk's handle. "mine" means the sender buys;
    "yours" means the sender sells. If the sender is the counterparty, our side is the opposite.
    """
    w = taker_word.strip().lower()
    if w in BUY_WORDS:
        taker_buys = True
    elif w in SELL_WORDS:
        taker_buys = False
    else:
        return {
            "error": f"not a taking word: {taker_word!r}",
            "buy_words": sorted(BUY_WORDS),
            "sell_words": sorted(SELL_WORDS),
        }
    we_are_taker = taker_handle.strip() == our_trader.strip()
    we_buy = taker_buys if we_are_taker else not taker_buys
    return {
        "side": "buy" if we_buy else "sell",
        "because": f"{taker_handle} said {w!r} so {taker_handle} {'buys' if taker_buys else 'sells'}"
        f"{'' if we_are_taker else '; they are the counterparty, so we do the opposite'}",
    }


@mcp.tool()
def check_ticket(ticket: TradeTicket) -> dict[str, Any]:
    """Run the desk's deterministic checks on your draft ticket (the full ticket object).

    Returns any flags (off-market price, off-tick, unknown or suspended counterparty, invalid
    tenor, missing fields). Flags are for a human to review; still report the price and size
    that were actually agreed.
    """
    return {"flags": validate(ticket)}


def main() -> None:
    """Serve the reference-data tools over stdio."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    a = ap.parse_args()
    mcp.run(transport=a.transport)


if __name__ == "__main__":
    main()

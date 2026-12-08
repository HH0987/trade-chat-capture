"""MCP server for physical cargo deals: grades, benchmarks, shorthand parsing, deal checks.

Deliberately has no tool that reads the recap email for the agent. The agent reads the
whole thread itself; code parses the recap separately afterwards. Keeping the two readings
independent is what makes the chat-vs-recap cross-check worth anything.

    python -m mcp_server.physical_server
"""

from __future__ import annotations

import argparse
from typing import Any

from mcp.server.fastmcp import FastMCP

from tradechat.physical import parsing
from tradechat.physical.refdata import BENCHMARKS, DISCHARGE_PORTS, GRADES
from tradechat.physical.schema import PhysicalDeal
from tradechat.physical.validate import validate_deal
from tradechat.refdata import COUNTERPARTIES, TRADER_DIRECTORY

mcp = FastMCP("desk-physical")


@mcp.tool()
def list_grades() -> dict[str, Any]:
    """Grade codes with name, quantity unit, typical cargo size, pricing benchmark and FOB load ports."""
    return {
        "grades": [
            {
                "code": k,
                "name": g["name"],
                "unit": g["unit"],
                "typical_qty": g["typical_qty"],
                "benchmark": g["benchmark"],
                "load_ports": g["load_ports"],
            }
            for k, g in GRADES.items()
        ],
        "discharge_ports": DISCHARGE_PORTS,
    }


@mcp.tool()
def list_benchmarks() -> dict[str, Any]:
    """Benchmark codes and names. 'Dated', 'DTD' and 'Dated Brent' all mean DATED_BRENT."""
    return {"benchmarks": [{"code": k, **v} for k, v in BENCHMARKS.items()]}


@mcp.tool()
def lookup_counterparty(handle: str) -> dict[str, Any]:
    """Chat handle -> counterparty code and credit status. found=False if not in the directory."""
    code = TRADER_DIRECTORY.get(handle.strip())
    if code is None:
        return {"handle": handle, "found": False}
    return {"handle": handle, "found": True, "code": code, **COUNTERPARTIES[code]}


@mcp.tool()
def parse_quantity(text: str) -> dict[str, Any]:
    """Quantity shorthand -> number and unit.

    '600kb' = 600000 bbl, '1.2mb' = 1200000 bbl,
    '30kt' = 30000 mt. Pass just the quantity text, e.g. '600kb'.
    """
    return parsing.parse_quantity(text)


@mcp.tool()
def parse_dates(text: str) -> dict[str, Any]:
    """Date range shorthand -> ISO start/end.

    E.g. '12-14 Jan', 'Jan 12-14', '30 Jan - 2 Feb'.
    A month with no year means the next such month on or after the trade date. Use for laycans.
    """
    return parsing.parse_dates(text)


@mcp.tool()
def parse_pricing_window(text: str) -> dict[str, Any]:
    """Pricing period shorthand -> structured window.

    '2-1-2 around BL', '5 quotes after BL',
    'fixed pricing 18-27 Jan', 'Jan avg'. Returns the exact object to put in price.window.
    """
    return parsing.parse_pricing_window(text)


@mcp.tool()
def parse_differential(text: str) -> dict[str, Any]:
    """Differential shorthand -> number: '+0.55', '-1.35', '+55c' (= 0.55), '+8.25 $/mt'."""
    return parsing.parse_differential(text)


@mcp.tool()
def check_deal(deal: PhysicalDeal) -> dict[str, Any]:
    """Run the desk's rules on your draft deal (the full deal object) and return any flags.

    Flags go to a person; do not change the agreed terms because of them.
    """
    return {"flags": validate_deal(deal)}


def main() -> None:
    """Serve the physical deal tools over stdio."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    mcp.run(transport=ap.parse_args().transport)


if __name__ == "__main__":
    main()

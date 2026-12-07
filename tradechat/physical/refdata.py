"""Synthetic reference data for physical cargo deals.

Grade names, ports and benchmark names are real market terms; all differentials, sizes
and counterparties are invented and only need to be plausible for sense checks.
"""
from __future__ import annotations

from datetime import date

TRADE_DATE = date(2026, 12, 4)
OUR_COMPANY = "Fulham Energy Trading Ltd"

BENCHMARKS = {
    "DATED_BRENT": {"name": "Dated Brent", "per": "bbl"},
    "PLATTS_CIF_NWE_ULSD": {"name": "Platts CIF NWE ULSD 10ppm", "per": "mt"},
    "PLATTS_CIF_NWE_FO1": {"name": "Platts CIF NWE Fuel Oil 1.0%", "per": "mt"},
}

GRADES = {
    "FORTIES": {"name": "Forties", "unit": "bbl", "typical_qty": 600_000, "benchmark": "DATED_BRENT",
                "load_ports": ["Hound Point"], "market_diff": 0.45, "diff_limit": 1.50},
    "EKOFISK": {"name": "Ekofisk", "unit": "bbl", "typical_qty": 600_000, "benchmark": "DATED_BRENT",
                "load_ports": ["Teesside"], "market_diff": 0.95, "diff_limit": 1.50},
    "JOHAN_SVERDRUP": {"name": "Johan Sverdrup", "unit": "bbl", "typical_qty": 600_000, "benchmark": "DATED_BRENT",
                       "load_ports": ["Mongstad"], "market_diff": -0.80, "diff_limit": 1.50},
    "WTI_MIDLAND": {"name": "WTI Midland", "unit": "bbl", "typical_qty": 700_000, "benchmark": "DATED_BRENT",
                    "load_ports": [], "market_diff": 1.25, "diff_limit": 1.50},
    "ULSD_10PPM": {"name": "ULSD 10ppm", "unit": "mt", "typical_qty": 30_000, "benchmark": "PLATTS_CIF_NWE_ULSD",
                   "load_ports": ["Rotterdam", "Antwerp", "Amsterdam"], "market_diff": 4.50, "diff_limit": 25.0},
    "FUEL_OIL_1PCT": {"name": "Fuel oil 1.0%", "unit": "mt", "typical_qty": 30_000, "benchmark": "PLATTS_CIF_NWE_FO1",
                      "load_ports": ["Rotterdam", "Gdansk"], "market_diff": 18.0, "diff_limit": 25.0},
}

# Ports where cargoes are delivered on a CIF/DES basis.
DISCHARGE_PORTS = ["Rotterdam", "Wilhelmshaven", "Milford Haven", "Fawley", "Gdansk", "Antwerp"]

GTCS = ["BP 2015 GTCs", "Shell 2020 GTCs", "Northgate 2022 GTCs", "Fulham 2024 GTCs"]
SECURITY_WORDS = {"LC": "Documentary LC", "SBLC": "Standby LC", "OPEN": "Open credit"}

# Counterparties re-use the futures desk directory (tradechat.refdata).

"""Physical cargo reference data, loaded from tradechat/refdata_files/physical.json.

Grade names, ports and benchmark names are real market terms; all differentials and sizes
are synthetic. Swap the file per environment with TRADECHAT_REFDATA_DIR.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ..refdata_loader import physical as _phys

TRADE_DATE = date(2026, 12, 4)  # as-of date of the synthetic test threads

_p = _phys()
OUR_COMPANY: str = _p.our_company
BENCHMARKS: dict[str, dict[str, Any]] = {k: v.model_dump() for k, v in _p.benchmarks.items()}
GRADES: dict[str, dict[str, Any]] = {k: v.model_dump() for k, v in _p.grades.items()}
DISCHARGE_PORTS: list[str] = _p.discharge_ports
GTCS: list[str] = _p.gtcs
SECURITY_WORDS: dict[str, str] = _p.security_words

"""Load and validate reference data files.

Reference data (contracts, counterparties, grades, ports) lives in JSON files, not code, so
each environment can supply its own (TRADECHAT_REFDATA_DIR). Files are validated when the
process starts: a missing field, a counterparty code the directory points at but that
doesn't exist, or a grade with an unknown benchmark stops the process with a clear error.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .settings import settings

PACKAGED = Path(__file__).resolve().parent / "refdata_files"


class ContractSpec(BaseModel):
    """One futures contract: exchange, lot size, tick, currency."""

    name: str
    unit: str
    lot_size: float = Field(gt=0)
    lot_unit: str
    tick: float = Field(gt=0)
    off_market_abs: float = Field(gt=0)
    front_price: float
    monthly_roll: float


class FuturesData(BaseModel):
    """Futures reference data: contract specs, product aliases, forward curves."""

    as_of: str
    contracts: dict[str, ContractSpec]
    product_aliases: dict[str, list[str]]

    @model_validator(mode="after")
    def _aliases_known(self) -> FuturesData:
        unknown = set(self.product_aliases) - set(self.contracts)
        if unknown:
            raise ValueError(f"aliases for unknown products: {sorted(unknown)}")
        return self


class Counterparty(BaseModel):
    """A legal entity we trade with, and whether it is active."""

    name: str
    status: Literal["active", "suspended"]


class CounterpartyData(BaseModel):
    """Counterparties and the trader directory mapping chat handles to them."""

    counterparties: dict[str, Counterparty]
    trader_directory: dict[str, str]

    @model_validator(mode="after")
    def _directory_points_at_real_codes(self) -> CounterpartyData:
        bad = {h: c for h, c in self.trader_directory.items() if c not in self.counterparties}
        if bad:
            raise ValueError(f"trader_directory points at unknown counterparty codes: {bad}")
        return self


class Benchmark(BaseModel):
    """A price benchmark a physical cargo can price against."""

    name: str
    per: Literal["bbl", "mt"]


class Grade(BaseModel):
    """A crude grade: typical size, load ports, benchmark and normal differential."""

    name: str
    unit: Literal["bbl", "mt"]
    typical_qty: float = Field(gt=0)
    benchmark: str
    load_ports: list[str]
    market_diff: float
    diff_limit: float = Field(gt=0)


class PhysicalData(BaseModel):
    """Physical reference data: grades, benchmarks, ports and GTCs."""

    our_company: str
    benchmarks: dict[str, Benchmark]
    grades: dict[str, Grade]
    discharge_ports: list[str]
    gtcs: list[str]
    security_words: dict[str, str]

    @model_validator(mode="after")
    def _grades_use_known_benchmarks(self) -> PhysicalData:
        bad = {k: g.benchmark for k, g in self.grades.items() if g.benchmark not in self.benchmarks}
        if bad:
            raise ValueError(f"grades reference unknown benchmarks: {bad}")
        return self


def _path(name: str) -> Path:
    d = settings().refdata_dir
    p = Path(d) / name if d else PACKAGED / name
    if not p.exists():
        raise FileNotFoundError(f"reference data file not found: {p}")
    return p


def _load[M: BaseModel](name: str, model: type[M]) -> M:
    raw = json.loads(_path(name).read_text())
    raw.pop("_comment", None)
    try:
        return model.model_validate(raw)
    except Exception as e:
        raise RuntimeError(f"invalid reference data in {name}: {e}") from e


@cache
def futures() -> FuturesData:
    """Futures reference data, validated and loaded once."""
    return _load("futures.json", FuturesData)


@cache
def counterparties() -> CounterpartyData:
    """Counterparty reference data, validated and loaded once."""
    return _load("counterparties.json", CounterpartyData)


@cache
def physical() -> PhysicalData:
    """Physical reference data, validated and loaded once."""
    return _load("physical.json", PhysicalData)

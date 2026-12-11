"""The hackathon's data, its scoring rules, and the number and date parsing both solutions share.

Scoring follows compatibl/hackathon2024 ``HackathonSolution.get_score_item``:

- each of the 17 fields scores 1 if it matches the answer key, 0 otherwise;
- an empty answer where the key has a value (or the reverse) scores 0;
- dates match if they parse to the same day, numbers if they parse to the same value
  (with k/m/mm/bn suffixes), everything else must be the identical string;
- a value containing "error", "escalation" or "?" scores 0;
- the score is matched fields / (17 x trades x trials).

One difference: they parse dates with ``dateparser``; we use ``dateutil``, which is already
installed. For the ISO dates both solutions output, the two give the same answer.
"""

from __future__ import annotations

import csv
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

from dateutil import parser as dateparser

DATA = Path(__file__).resolve().parents[2] / "data" / "compatibl"

FIELDS = (
    "effective_date",
    "maturity_date",
    "tenor_years",
    "pay_leg_notional",
    "pay_leg_ccy",
    "pay_leg_freq_months",
    "pay_leg_basis",
    "pay_leg_float_index",
    "pay_leg_float_spread_bp",
    "pay_leg_fixed_rate_pct",
    "rec_leg_notional",
    "rec_leg_ccy",
    "rec_leg_freq_months",
    "rec_leg_basis",
    "rec_leg_float_index",
    "rec_leg_float_spread_bp",
    "rec_leg_fixed_rate_pct",
)
NUMBER_FIELDS = {
    "tenor_years",
    "pay_leg_notional",
    "pay_leg_freq_months",
    "pay_leg_float_spread_bp",
    "pay_leg_fixed_rate_pct",
    "rec_leg_notional",
    "rec_leg_freq_months",
    "rec_leg_float_spread_bp",
    "rec_leg_fixed_rate_pct",
}
ERROR_KEYWORDS = ("error", "escalation", "?")

Output = dict[str, str | None]


@dataclass
class Trade:
    """One hackathon trade: its id, the trader's text and the answer key."""

    trade_id: int
    text: str
    expected: Output


def load_trades() -> list[Trade]:
    """Load the 12 public trades with their answer keys."""
    with open(DATA / "expected.csv", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    return [
        Trade(int(r["trade_id"]), r["entry_text"], {k: (r[k] or None) for k in FIELDS})
        for r in sorted(rows, key=lambda r: int(r["trade_id"]))
    ]


# ---------- number parsing (their NumberEntry, plus number words) ----------

_SUFFIX_RE = re.compile(r"(\d+(\.\d+)?)([kmb]|mm|bb|bn|thousand|thousands|mil|million|millions|billion|billions)?\b")
_SCALE = {
    **dict.fromkeys(("k", "thousand", "thousands"), 1e3),
    **dict.fromkeys(("m", "mm", "mil", "million", "millions"), 1e6),
    **dict.fromkeys(("b", "bb", "bn", "billion", "billions"), 1e9),
}
_UNITS = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
        "sixteen seventeen eighteen nineteen".split()
    )
}
_TENS = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}


def words_to_number(text: str) -> float | None:
    """Parse "three point five", "twenty", "one hundred and five"; None if it isn't number words."""
    words = re.findall(r"[a-z]+", text.lower().replace("-", " "))
    words = [w for w in words if w not in ("and", "percent", "per", "cent", "basis", "points", "bp", "bps")]
    if not words:
        return None
    if "point" in words:
        i = words.index("point")
        whole = words_to_number(" ".join(words[:i])) if i else 0.0
        digits = [_UNITS.get(w) for w in words[i + 1 :]]
        if whole is None or not digits or any(d is None or d > 9 for d in digits):  # noqa: PLR2004
            return None
        return float(f"{int(whole)}." + "".join(str(d) for d in digits))
    total, current = 0.0, 0.0
    for w in words:
        if w in _UNITS:
            current += _UNITS[w]
        elif w in _TENS:
            current += _TENS[w]
        elif w == "hundred":
            current = max(current, 1) * 100
        elif w in ("thousand", "million", "billion"):
            total += max(current, 1) * _SCALE[w]
            current = 0
        else:
            return None
    return total + current


def parse_number(text: str) -> float | None:
    """Their NumberEntry: digits with an optional k/m/bn suffix, else number words. None if neither."""
    s = text.replace(",", "").lower().strip()
    m = _SUFFIX_RE.match(s)
    if m:
        value = float(m.group(1))
        return value * _SCALE[m.group(3)] if m.group(3) else value
    return words_to_number(s)


def to_int_or_float(value: float) -> int | float:
    """Their FloatUtil.to_int_or_float: 3.0 -> 3, 3.45 stays 3.45."""
    r = round(value)
    return r if abs(r - value) < 1e-9 else value  # noqa: PLR2004


def number_text(value: float | None) -> str | None:
    """Format a number as the scorer's string form."""
    return None if value is None else str(to_int_or_float(value))


def iso_date(text: str) -> str | None:
    """yyyy-mm-dd if the text parses as a date, else None."""
    try:
        return dateparser.parse(text).strftime("%Y-%m-%d")
    except (ValueError, OverflowError):
        return None


# ---------- scoring ----------


def field_matches(name: str, actual: str | None, expected: str | None) -> bool:
    """Their get_score_item rule for one field."""
    if actual and any(k in actual.lower() for k in ERROR_KEYWORDS):
        return False
    if not (actual and expected):
        return actual == expected
    if actual.strip() == expected.strip():
        return True
    if "date" in name:
        a, e = iso_date(actual), iso_date(expected)
        return a is not None and a == e
    if name in NUMBER_FIELDS:
        a2, e2 = parse_number(actual), parse_number(expected)
        return a2 is not None and a2 == e2
    return False


@dataclass
class Score:
    """Matched fields per trade and field, over every trial."""

    trials: int
    per_trade: dict[int, int] = field(default_factory=dict)
    per_field: dict[str, int] = field(default_factory=dict)
    total: int = 0
    max_total: int = 0

    @property
    def pct(self) -> float:
        """The hackathon score: matched fields as a percentage."""
        return 100 * self.total / self.max_total if self.max_total else 0.0


def score(trades: list[Trade], outputs: dict[int, list[Output]]) -> Score:
    """Score every trial of every trade in ``outputs`` against the answer key."""
    trials = max((len(v) for v in outputs.values()), default=0)
    s = Score(trials=trials, per_field=dict.fromkeys(FIELDS, 0))
    for t in trades:
        runs = outputs.get(t.trade_id, [])
        s.per_trade[t.trade_id] = 0
        for out in runs:
            for f in FIELDS:
                ok = field_matches(f, out.get(f), t.expected[f])
                s.per_trade[t.trade_id] += ok
                s.per_field[f] += ok
                s.total += ok
            s.max_total += len(FIELDS)
    return s


def bootstrap_ci(per_trade: dict[int, int], per_trade_max: int, n: int = 10_000, seed: int = 0) -> tuple[float, float]:
    """95% interval for the score, resampling whole trades (fields within a trade aren't independent)."""
    ids = list(per_trade)
    if not ids or not per_trade_max:
        return (0.0, 0.0)
    rng = random.Random(seed)
    stats = sorted(100 * sum(per_trade[rng.choice(ids)] for _ in ids) / (per_trade_max * len(ids)) for _ in range(n))
    return stats[int(0.025 * n)], stats[int(0.975 * n) - 1]

import asyncio

import pytest

from eval.compatibl.run import corrected, report
from eval.compatibl.score import FIELDS, bootstrap_ci, field_matches, load_trades, parse_number, score
from eval.compatibl.solutions import (
    LegReading,
    SwapReading,
    baseline_fields,
    currency_code,
    date_iso,
    freq_months,
    notional,
    quoted,
    rate_pct,
    spread_bp,
    tenor_years,
    to_fields,
)

TRADES = {t.trade_id: t for t in load_trades()}


def test_data_is_the_12_public_trades():
    assert sorted(TRADES) == list(range(1, 13))
    assert TRADES[2].expected["pay_leg_float_index"] == "6M Term SOFR"
    assert all(len(t.expected) == len(FIELDS) == 17 for t in TRADES.values())


def test_scoring_follows_their_rules():
    assert field_matches("tenor_years", "10.0", "10")
    assert field_matches("pay_leg_notional", "10m", "10000000")
    assert field_matches("effective_date", "November 10, 2009", "2009-11-10")
    assert not field_matches("pay_leg_basis", "ACT/360", "act/360")  # text fields are exact
    assert not field_matches("pay_leg_ccy", "USD", None)  # a value where the key is empty scores 0
    assert not field_matches("pay_leg_ccy", "", None)  # so does an empty string
    assert field_matches("pay_leg_ccy", None, None)
    assert not field_matches("tenor_years", "error: 10", "10")
    assert parse_number("three point five") == 3.5
    assert parse_number("twenty") == 20


def test_key_scores_100_and_empty_output_scores_the_blank_fields():
    perfect = {i: [t.expected] for i, t in TRADES.items()}
    assert score(list(TRADES.values()), perfect).pct == 100
    blank = {i: [dict.fromkeys(FIELDS)] for i in TRADES}
    s = score(list(TRADES.values()), blank)
    filled = sum(v is not None for t in TRADES.values() for v in t.expected.values())
    assert s.total == 12 * 17 - filled
    lo, hi = bootstrap_ci(s.per_trade, 17)
    assert lo <= s.pct <= hi


def test_conversions():
    assert currency_code("USD") == "USD"
    assert currency_code("yen") == "JPY"
    assert currency_code("¥") == "JPY"
    assert rate_pct("three point five percent") == "3.5"
    assert rate_pct("4.50%") == "4.5"
    assert spread_bp("plus twenty basis points") == "20"
    assert spread_bp("plus 32bps spread") == "32"
    assert spread_bp("+0.25%") == "25"
    assert notional("$100mm") == "100000000"
    assert notional("¥5bn") == "5000000000"
    assert notional("USD 25 million") == "25000000"
    assert freq_months("semi-annual") == "6"
    assert freq_months("quarterly") == "3"
    assert tenor_years("10 y maturity") == "10"
    assert tenor_years("maturity 10y") == "10"
    assert tenor_years("ten years") == "10"
    assert date_iso("December 20th, 2023") == "2023-12-20"
    assert date_iso("Jan 10") is None  # never invent a year


def test_quotes_must_be_in_the_text():
    text = "We pay 3.45% vs SOFR"
    assert quoted("3.45%", text) == "3.45%"
    assert quoted("6M Term SOFR", text) is None
    reading = SwapReading(
        direction="we pay fixed",
        legs=[
            LegReading(payer="we", rate_type="fixed", fixed_rate="3.45%", currency="USD"),  # USD isn't in the text
            LegReading(payer="they", rate_type="float", float_index="SOFR"),
        ],
    )
    out = to_fields(reading, text)
    assert out["pay_leg_fixed_rate_pct"] == "3.45"
    assert out["pay_leg_ccy"] is None
    assert out["rec_leg_float_index"] == "SOFR"


def leg(payer, kind, **kw):
    return LegReading(payer=payer, rate_type=kind, **kw)


# What a careful reader of each text would quote. If the model reads like this, the code must
# produce the answer key (trade 6 aside, where we follow market convention).
READINGS = {
    1: SwapReading(
        direction="long = pay fixed",
        tenor="10y",
        legs=[leg("we", "fixed", fixed_rate="3.45%"), leg("they", "float", float_index="SOFR")],
    ),
    2: SwapReading(
        direction="bank pays float",
        effective_date="10 November 2009",
        tenor="5y",
        legs=[
            leg(
                "we", "float", notional="10m", float_index="6M Term SOFR", frequency="semi-annual", day_count="act/360"
            ),
            leg("they", "fixed", notional="10m", fixed_rate="3.45%", frequency="semi-annual", day_count="30/360"),
        ],
    ),
    3: SwapReading(
        direction="we pay EUR",
        tenor="10 y",
        legs=[
            leg("they", "fixed", currency="USD", fixed_rate="2.3%"),
            leg("we", "fixed", currency="EUR", fixed_rate="1.7%"),
        ],
    ),
    4: SwapReading(
        direction="client pays EUR",
        tenor="5y",
        legs=[
            leg("they", "fixed", currency="EUR", fixed_rate="6%", frequency="semiannual", day_count="30/360"),
            leg("we", "fixed", currency="USD", fixed_rate="7.5%", frequency="semiannual", day_count="30/360"),
        ],
    ),
    5: SwapReading(
        direction="we pay fixed",
        tenor="10 years",
        legs=[
            leg("we", "fixed", currency="USD", fixed_rate="3.35%", frequency="quarterly"),
            leg("they", "float", float_index="SOFR", frequency="quarterly"),
        ],
    ),
    6: SwapReading(
        direction="sell = receive fixed",
        maturity_date="November 18, 2027",
        legs=[leg("they", "fixed", fixed_rate="three point five percent"), leg("we", "float", float_index="SOFR")],
    ),
    7: SwapReading(
        direction="we receive fixed",
        effective_date="Nov 19, 2024",
        tenor="10y",
        legs=[leg("they", "fixed"), leg("we", "float", float_index="SOFR")],
    ),
    8: SwapReading(direction="we pay fixed", tenor="10y", legs=[leg("we", "fixed", fixed_rate="2.90%")]),
    9: SwapReading(
        direction="we receive fixed",
        effective_date="November 18, 2024",
        tenor="10-year",
        legs=[
            leg("they", "fixed", fixed_rate="3.5"),
            leg("we", "float", float_index="SOFR", spread="plus twenty basis points"),
        ],
    ),
    10: SwapReading(
        direction="receiving fixed",
        effective_date="December 20th, 2023",
        tenor="2-year",
        legs=[
            leg("they", "fixed", fixed_rate="4.50%", notional="$100mm"),
            leg("we", "float", float_index="1-month SOFR", notional="$100mm"),
        ],
    ),
    11: SwapReading(
        direction="paying USD",
        tenor="2-year",
        legs=[
            leg("we", "unknown", currency="USD"),
            leg("they", "unknown", currency="JPY", spread="plus 32bps", notional="¥5bn"),
        ],
    ),
    12: SwapReading(
        direction="paying EUR",
        tenor="2-year",
        legs=[
            leg("we", "unknown", currency="EUR"),
            leg("they", "unknown", currency="USD", spread="plus 85 basis points", notional="$100mm"),
        ],
    ),
}


@pytest.mark.parametrize("trade_id", sorted(READINGS))
def test_a_careful_reading_converts_to_the_key(trade_id):
    t = corrected([TRADES[trade_id]])[0]
    out = to_fields(READINGS[trade_id], t.text)
    assert {f: out[f] for f in FIELDS if not field_matches(f, out[f], t.expected[f])} == {}


def test_baseline_cleanup_matches_theirs():
    reply = (
        'Sure!\n```json\n{"tenor_years": 10, "pay_leg_notional": "10m", "effective_date": "Nov 19, 2024",'
        ' "pay_leg_ccy": "USD", "rec_leg_fixed_rate_pct": 3.5, "maturity_date": "soon"}\n```'
    )
    out = baseline_fields(reply)
    assert out["tenor_years"] == "10"
    assert out["pay_leg_notional"] == "10000000"
    assert out["effective_date"] == "2024-11-19"
    assert out["rec_leg_fixed_rate_pct"] == "3.5"
    assert "error" in out["maturity_date"]
    assert baseline_fields("no json here") == dict.fromkeys(FIELDS)


def test_ours_end_to_end_with_a_stand_in_model(capsys):
    from pydantic_ai.models.test import TestModel

    from eval.compatibl.run import run_solution
    from eval.compatibl.solutions import Ours

    t = TRADES[9]
    model = TestModel(custom_output_args=READINGS[9].model_dump())
    outputs = asyncio.run(run_solution(Ours(model=model), [t], trials=2, concurrency=1))
    rep = report("ours", [t], outputs)
    assert rep["score_pct"] == 100
    assert rep["trials"] == 2

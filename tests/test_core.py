import json
from pathlib import Path

from tradechat.baseline import find_tenor
from tradechat.generator import generate
from tradechat.refdata import curve_price
from tradechat.schema import Chat, Product, Side, Status, Structure, TradeTicket
from tradechat.validate import validate

ROOT = Path(__file__).resolve().parent.parent


def ticket(**kw):
    base = dict(
        status=Status.DONE,
        side=Side.BUY,
        product=Product.BRENT,
        structure=Structure.OUTRIGHT,
        tenor="MAR27",
        volume_lots=50.0,
        price=curve_price("BRENT", "MAR27"),
        counterparty_trader="jmercer_ngt",
        counterparty="NGET",
    )
    base.update(kw)
    return TradeTicket(**base)


def flags(t):
    return {f["flag"] for f in validate(t)}


def test_clean_ticket_has_no_flags():
    assert flags(ticket()) == set()


def test_off_market_and_off_tick():
    assert "OFF_MARKET" in flags(ticket(price=80.00))
    assert "OFF_TICK" in flags(ticket(price=71.645))


def test_counterparty_checks():
    assert "UNKNOWN_COUNTERPARTY" in flags(ticket(counterparty_trader="nobody", counterparty=None))
    assert "COUNTERPARTY_SUSPENDED" in flags(ticket(counterparty_trader="m.novak_ost", counterparty="OSTR"))


def test_spread_priced_leg1_minus_leg2():
    assert abs(curve_price("BRENT", "MAR27/APR27") - 0.38) < 1e-9
    assert flags(ticket(structure=Structure.SPREAD, tenor="MAR27/APR27", price=0.38)) == set()


def test_non_done_not_validated():
    assert validate(TradeTicket(status=Status.DISCUSSED)) == []


def test_tenor_shorthand():
    assert find_tenor("brent H7 pls") == ("MAR27", False)
    assert find_tenor("ice go V7-X7") == ("OCT27/NOV27", True)
    assert find_tenor("Mar/Apr spread") == ("MAR27/APR27", True)


def test_generator_is_deterministic_and_labels_are_valid():
    a, b = generate(30, 5), generate(30, 5)
    assert a == b
    for row in a:
        Chat.model_validate(row["chat"])
        t = TradeTicket.model_validate(row["truth"])
        if t.status == Status.DONE:
            assert all(getattr(t, f) is not None for f in ("side", "product", "tenor", "volume_lots", "price"))
        else:
            assert t.side is None and t.price is None


def test_committed_test_set_matches_generator():
    """data/test_set.jsonl must be reproducible from the generator (no hand edits)."""
    rows = [json.loads(line) for line in open(ROOT / "data" / "test_set.jsonl")]
    assert rows == generate(len(rows), 7)


def test_schema_rules():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ticket(tenor="March27")
    with pytest.raises(ValidationError):
        ticket(volume_lots=-5)
    with pytest.raises(ValidationError):
        ticket(structure=Structure.SPREAD, tenor="MAR27")
    t = TradeTicket(status=Status.CANCELLED, side=Side.BUY, price=70.0)
    assert t.side is None and t.price is None

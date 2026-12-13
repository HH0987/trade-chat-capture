"""The futures reader with a stand-in model: one call in, conversions in code, quotes checked.

This checks the wiring and the conversions without an API key. It says nothing about how well
a real model reads; the eval does that.
"""

import asyncio

from pydantic_ai.models.test import TestModel

from tradechat.agent import TicketReader, our_side, product_code, to_lots
from tradechat.schema import Chat, Message, Side

CHAT = Chat(
    chat_id="x",
    trade_date="2026-12-04",
    our_trader="jfox",
    messages=[
        Message(ts="08:00:00", speaker="jfox", text="b feb 72.40/45 in 30kb"),
        Message(ts="08:00:05", speaker="lucia.calder", text="yours at 40"),
        Message(ts="08:00:07", speaker="jfox", text="done"),
    ],
)
READING = {
    "status": "done",
    "taker_handle": "lucia.calder",
    "taking_word": "yours",
    "product_words": "b",
    "tenor_words": "feb",
    "volume_words": "30kb",
    "price": 72.40,
    "counterparty_trader": "lucia.calder",
}


def read(reading):
    return asyncio.run(TicketReader(model=TestModel(custom_output_args=reading)).extract(CHAT))


def test_one_call_and_code_does_the_conversions():
    t, meta = read(READING)
    assert meta["model_calls"] == 1 and meta["tool_calls"] == []
    # The counterparty said "yours": they sell, so we buy. Worked out in code, not by the model.
    assert t.side == Side.BUY
    assert (t.product, t.tenor, t.structure.value, t.volume_lots, t.price) == ("BRENT", "FEB27", "outright", 30, 72.40)
    assert t.counterparty == "CALD"  # from the handle, in code


def test_words_not_in_the_chat_are_dropped():
    t, _ = read(READING | {"product_words": "wti", "taking_word": "lift", "counterparty_trader": "someone.else"})
    assert t.product is None and t.side is None and t.counterparty_trader is None
    assert t.tenor == "FEB27"  # the rest still comes through


def test_not_done_carries_status_only():
    t, _ = read({"status": "discussed", "product_words": "b", "price": 72.4})
    assert t.status.value == "discussed" and t.product is None and t.price is None


def test_side_product_and_lots():
    assert our_side("s.okafor", "yours", "jfox") == Side.BUY  # counterparty sells, we buy
    assert our_side("jfox", "mine", "jfox") == Side.BUY
    assert our_side("jfox", "hit", "jfox") == Side.SELL
    assert our_side("jfox", "maybe", "jfox") is None
    assert product_code("cl") == "WTI" and product_code("Henry") == "HH" and product_code("ice go") == "GASOIL"
    assert to_lots("50kb", "BRENT") == 50
    assert to_lots("5kt", "GASOIL") == 50  # 100 mt per lot
    assert to_lots("25MW", "TTF") == 25
    assert to_lots("20 lots", "WTI") == 20
    assert to_lots("5kt", "BRENT") is None  # tonnes don't fit a barrel contract: left for a person

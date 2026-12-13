"""Reads a futures chat into a trade ticket with one model call.

The model doesn't convert anything. It says what the chat says, under ``FuturesReading``:
who sent the message that took the price and the exact word they used, the product, tenor
and volume as written, the agreed price, and the other side's handle. Plain code then does
every conversion that used to be a tool call: our side from the taking word, the product
code, the canonical tenor and structure, volume in lots, and the counterparty code.

Every quoted word is checked against the chat; one that isn't there is dropped, so a field
the model made up comes out empty and gets flagged, rather than booked.

Model is set with TRADECHAT_MODEL, e.g. "google_genai:gemini-3.5-flash-lite".
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .baseline import find_tenor
from .llm import DEFAULT_MODEL, Reader, run_many
from .refdata import CONTRACT_SPECS, PRODUCT_ALIASES
from .schema import Chat, Side, Status, Structure, TradeTicket
from .validate import enrich

__all__ = ["DEFAULT_MODEL", "FuturesReading", "TicketReader", "extract_many", "render_chat", "to_ticket"]

SYSTEM_PROMPT = """You read an instant-message chat between our trader and a counterparty trader on a
commodities futures desk, and report what was agreed. Quote the chat's own words; do not convert
anything. A ticket booked for a trade that never happened is the worst possible error.

Status
- DONE only if the maker confirms ("done", "deal", "agreed", or confirms an amendment).
- An amendment both sides agree to replaces the original size or price; a refused amendment
  changes nothing. A trade cancelled and not re-done is CANCELLED; a cancelled trade that is
  re-done is DONE with the re-done terms.
- Indications, "will come back", "too wide" and unanswered asks are DISCUSSED.
- For CANCELLED and DISCUSSED, leave every other field empty.

What to report for a DONE trade
- taker_handle: the handle that sent the message taking the price.
- taking_word: the single word in that message that took it, exactly as written: "mine", "yours",
  "lift", "hit", "pay", "sell", "buy", "bought", "sold". For a trade cancelled and re-done
  ("redo same level"), give the word from the original take.
- product_words: the product exactly as written, e.g. "cl", "b", "ice go", "henry", "dutch gas".
- tenor_words: the contract month or spread exactly as written, e.g. "H7", "Mar", "mar27/apr27".
- volume_words: the agreed size exactly as written, e.g. "50kb", "5kt", "25MW", "20 lots", "20".
- bid and offer: the two-way quote that was taken, as full numbers. "72.40/45" and "72.40 at 72.45"
  mean bid 72.40, offer 72.45; "+0.25 at +0.50" means bid 0.25, offer 0.50. Leave both empty if the
  trade was not done on a two-way quote.
- price: the agreed price as a full number: a price stated when the trade was done or later agreed
  as an amendment ("mine at 45" after 72.40/45 means 72.45). Calendar spreads are first leg minus
  second leg, e.g. +0.45 -> 0.45.
- counterparty_trader: the other side's exact chat handle.
- Use the terms actually agreed, even if they look wrong. Ignore small talk and any numbers in it.
"""

BUY_WORDS = frozenset({"mine", "lift", "lifted", "pay", "paid", "buy", "bought"})
SELL_WORDS = frozenset({"yours", "hit", "sell", "sold"})
PRICE_MATCH = 1e-9  # the model's price is "one side of the quote" if it equals bid or offer
VOLUME_RE = re.compile(r"([\d.,]+)\s*(k|m|mm)?\s*(lots?|bbls?|b|kb|mb|mt|t|kt|mw|mmbtu)?\b", re.I)


class FuturesReading(BaseModel):
    """What the chat says, in its own words. Code turns this into a TradeTicket."""

    status: Status
    taker_handle: str | None = Field(None, description="Handle that sent the message taking the price")
    taking_word: str | None = Field(None, description='The taking word as written, e.g. "mine", "yours"')
    product_words: str | None = Field(None, description='Product as written, e.g. "cl", "ice go"')
    tenor_words: str | None = Field(None, description='Month or spread as written, e.g. "H7", "mar27/apr27"')
    volume_words: str | None = Field(None, description='Agreed size as written, e.g. "50kb", "20 lots"')
    bid: float | None = Field(None, description="Bid of the two-way quote that was taken")
    offer: float | None = Field(None, description="Offer of the two-way quote that was taken")
    price: float | None = Field(None, description="Agreed price; spreads are first leg minus second leg")
    counterparty_trader: str | None = Field(None, description="The other side's exact chat handle")


def render_chat(chat: Chat) -> str:
    """Turn a chat into the plain text the model reads: header, then one line per message."""
    lines = [f"trade_date: {chat.trade_date}", f"our_trader: {chat.our_trader}", "chat:"]
    lines += [f"[{m.ts}] {m.speaker}: {m.text}" for m in chat.messages]
    return "\n".join(lines)


def _in_chat(words: str | None, chat: Chat) -> str | None:
    """Return the words if some message contains them (ignoring case), else None."""
    if not words or not words.strip():
        return None
    w = words.strip().lower()
    return words.strip() if any(w in m.text.lower() for m in chat.messages) else None


def taker_buys(taking_word: str) -> bool | None:
    """Whether the taker buys: "mine", "lift", "pay" buy; "yours", "hit", "sell" sell. None if unclear."""
    for w in re.findall(r"[a-z]+", taking_word.lower()):  # "I'll sell" and "mine x10" work too
        if w in BUY_WORDS:
            return True
        if w in SELL_WORDS:
            return False
    return None


def our_side(taker_handle: str, taking_word: str, our_trader: str) -> Side | None:
    """Our side from the taking message: "mine" means the sender buys; if they're the counterparty we sell."""
    buys = taker_buys(taking_word)
    if buys is None:
        return None
    we_buy = buys if taker_handle.strip() == our_trader.strip() else not buys
    return Side.BUY if we_buy else Side.SELL


def agreed_price(r: FuturesReading, taking: str | None) -> float | None:
    """Pick the side of the quote in code: the taker buys at the offer and sells at the bid.

    If the model's price is neither bid nor offer (an amendment, or a price stated on the
    take), the model's price stands.
    """
    buys = taker_buys(taking) if taking else None
    if r.bid is None or r.offer is None or buys is None:
        return r.price
    quoted = r.offer if buys else r.bid
    if r.price is None or any(abs(r.price - x) < PRICE_MATCH for x in (r.bid, r.offer)):
        return quoted
    return r.price


def product_code(words: str) -> str | None:
    """Trader's product word -> product code ('cl' -> WTI, 'ice go' -> GASOIL)."""
    t = words.strip().lower()
    for prod, aliases in PRODUCT_ALIASES.items():
        if t == prod.lower() or t in aliases:
            return prod
    return None


def to_lots(words: str, product: str | None) -> float | None:
    """Size as written -> exchange lots, using the contract's lot size. None if it doesn't fit."""
    m = VOLUME_RE.search(words.replace(",", ""))
    if not m or product not in CONTRACT_SPECS:
        return None
    n = float(m.group(1))
    scale = {"k": 1e3, "m": 1e6, "mm": 1e6}.get((m.group(2) or "").lower(), 1.0)
    unit = (m.group(3) or "lots").lower()
    spec = CONTRACT_SPECS[product]
    lot_unit, lot_size = spec["lot_unit"].lower(), float(spec["lot_size"])
    if unit in ("lot", "lots"):
        lots = n * scale
    elif unit in ("kb", "mb", "kt"):  # 50kb = 50,000 bbl; 5kt = 5,000 mt
        base = {"kb": ("bbl", 1e3), "mb": ("bbl", 1e6), "kt": ("mt", 1e3)}[unit]
        if base[0] != lot_unit:
            return None
        lots = n * base[1] / lot_size
    else:
        quantity_unit = {"b": "bbl", "bbl": "bbl", "bbls": "bbl", "t": "mt", "mt": "mt", "mw": "mw"}.get(unit, unit)
        if quantity_unit != lot_unit:
            return None
        lots = n * scale / lot_size
    return lots if lots > 0 else None


def to_ticket(r: FuturesReading, chat: Chat) -> TradeTicket:
    """Check each quote against the chat and convert it. Anything that doesn't check out stays empty."""
    if r.status != Status.DONE:
        return TradeTicket(status=r.status)
    taking = _in_chat(r.taking_word, chat)
    product = product_code(p) if (p := _in_chat(r.product_words, chat)) else None
    tenor_found = find_tenor(t) if (t := _in_chat(r.tenor_words, chat)) else None
    volume = to_lots(v, product) if (v := _in_chat(r.volume_words, chat)) else None
    handles = {m.speaker for m in chat.messages}
    cp = r.counterparty_trader if r.counterparty_trader in handles - {chat.our_trader} else None
    fields: dict[str, Any] = {
        "status": Status.DONE,
        "side": our_side(r.taker_handle, taking, chat.our_trader) if taking and r.taker_handle in handles else None,
        "product": product,
        "tenor": tenor_found[0] if tenor_found else None,
        "structure": (Structure.SPREAD if tenor_found[1] else Structure.OUTRIGHT) if tenor_found else None,
        "volume_lots": volume,
        "price": agreed_price(r, taking),
        "counterparty_trader": cp,
    }
    try:
        return enrich(TradeTicket(**fields))
    except ValidationError:  # e.g. a price that fails the schema: keep the rest, a person checks it
        return enrich(TradeTicket(**{**fields, "price": None}))


class TicketReader(Reader[FuturesReading]):
    """Reads a futures chat into a TradeTicket: one model call, conversions in code."""

    def __init__(self, model_name: str = DEFAULT_MODEL, model: Any = None):
        super().__init__(SYSTEM_PROMPT, FuturesReading, model_name, model)

    async def extract(self, chat: Chat) -> tuple[TradeTicket, dict[str, Any]]:
        """Read one chat and convert it to a ticket."""
        reading, meta = await self.run(render_chat(chat))
        return to_ticket(reading, chat), meta


async def extract_many(
    chats: list[Chat], model: str = DEFAULT_MODEL, concurrency: int | None = None
) -> list[tuple[TradeTicket | None, dict[str, Any]]]:
    """Read a batch of chats. Returns [(ticket or None, meta)]; failed items carry meta["error"]."""
    out = await run_many(TicketReader(model), [render_chat(c) for c in chats], concurrency)
    return [((to_ticket(r, c) if r is not None else None), meta) for (r, meta), c in zip(out, chats, strict=True)]

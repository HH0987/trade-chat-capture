"""Rule-based baseline extractor: regexes and keyword rules, no model.

It is here to give the LLM agent something to beat, and to show where rules break:
amendments, refused amendments, re-dos, shorthand prices and who said "mine".
"""

from __future__ import annotations

import re

from .refdata import MONTH_CODES, MONTHS, PRODUCT_ALIASES, TRADER_DIRECTORY
from .schema import Chat, Product, Side, Status, Structure, TradeTicket

DONE_WORDS = re.compile(r"\b(done|deal|agreed)\b", re.I)
CXL_WORDS = re.compile(r"\b(cxl|cancel\w*)\b", re.I)
NUM = re.compile(r"[+-]?\d+(?:\.\d+)?")

_mon = "|".join(m.lower() for m in MONTHS)
TENOR_RE = re.compile(
    rf"\b(?:({_mon})(?:-?(\d\d))?|([fghjkmnquvxz])(\d))(?:\s*[/-]\s*(?:({_mon})(?:-?(\d\d))?|([fghjkmnquvxz])(\d)))?\b",
    re.I,
)


def _one_tenor(mon, yy, code, digit) -> str | None:
    if mon:
        return mon.upper() + (yy or "27")
    if code:
        return MONTH_CODES[code.upper()] + "2" + digit
    return None


def find_tenor(text: str):
    """First tenor or spread mentioned in the text, with whether it is a spread."""
    for m in TENOR_RE.finditer(text):
        a = _one_tenor(*m.group(1, 2, 3, 4))
        b = _one_tenor(*m.group(5, 6, 7, 8))
        if a:
            return (f"{a}/{b}", True) if b else (a, False)
    return None


def find_product(text: str):
    """First product mentioned in the text, matching the longest alias first."""
    t = " " + text.lower() + " "
    for prod, aliases in PRODUCT_ALIASES.items():
        for a in sorted(aliases, key=len, reverse=True):
            if re.search(rf"(?<![\w.]){re.escape(a)}(?![\w.])", t):
                return prod
    return None


def extract(chat: Chat) -> TradeTicket:
    """Rule-based ticket extraction: the yardstick the agent has to beat."""
    msgs = chat.messages
    our = chat.our_trader
    others = [m.speaker for m in msgs if m.speaker != our]
    cp = others[0] if others else None

    done_idx = [i for i, m in enumerate(msgs) if DONE_WORDS.search(m.text)]
    cxl_idx = [i for i, m in enumerate(msgs) if CXL_WORDS.search(m.text)]
    if not done_idx:
        return TradeTicket(status=Status.DISCUSSED)
    if cxl_idx and max(cxl_idx) > max(done_idx):
        return TradeTicket(status=Status.CANCELLED)

    product = tenor = None
    spread = False
    for m in msgs:
        product = product or find_product(m.text)
        if tenor is None and (ft := find_tenor(m.text)):
            tenor, spread = ft

    # Side: first "mine"/"yours"/"lift"/"hit" before the first done.
    side = None
    for m in msgs[: done_idx[0] + 1]:
        low = m.text.lower()
        buy = re.search(r"\b(mine|lift|pay)\b", low)
        sell = re.search(r"\b(yours|hit|sell)\b", low)
        if buy or sell:
            taker_buys = bool(buy)
            we_buy = taker_buys if m.speaker == our else not taker_buys
            side = Side.BUY if we_buy else Side.SELL
            break

    # Price and volume: numbers in the taking message, else the confirm.
    price = volume = None
    for m in msgs[: done_idx[0] + 1][::-1]:
        low = m.text.lower()
        if price is None and (pm := re.search(r"\bat\s+([+-]?\d+(?:\.\d+)?)", low)):
            price = float(pm.group(1))
        if volume is None and re.search(r"\b(?:x|for\s+)?(\d+)\s*(?:lots|kb|mw)?\b(?!\.)", low):
            if re.search(r"\b(mine|yours|lift|hit|done|for)\b", low):
                nums = [n for n in re.findall(r"(?<![\d.])(\d{1,3})(?:\s*(?:lots|kb|mw))?(?![\d.])", low)]
                if nums:
                    volume = float(nums[0])
    return TradeTicket(
        status=Status.DONE,
        side=side,
        product=Product(product) if product else None,
        structure=Structure.SPREAD if spread else Structure.OUTRIGHT,
        tenor=tenor,
        volume_lots=volume,
        price=price,
        counterparty_trader=cp,
        counterparty=TRADER_DIRECTORY.get(cp) if cp else None,
    )

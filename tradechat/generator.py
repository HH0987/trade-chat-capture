"""Synthetic trader chats with ground-truth tickets.

Each scenario writes a short instant-message conversation between our trader and a
counterparty trader, plus the ticket a careful middle-office person would book from it.
The chats are deliberately messy: shorthand prices ("mine at 45"), exchange month codes
(H7), unit conversions (5kt of gasoil = 50 lots), amendments, cancellations, re-dos,
refused amendments, small talk with stray numbers, and who-said-"mine" traps.

Usage: python -m tradechat.generator --n 150 --seed 7 --out data/test_set.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
from dataclasses import dataclass, field

from .refdata import (
    CONTRACT_SPECS,
    COUNTERPARTIES,
    MONTH_CODES,
    OUR_TRADERS,
    PRODUCT_ALIASES,
    TENORS,
    TRADE_DATE,
    TRADER_DIRECTORY,
    UNKNOWN_HANDLES,
    curve_price,
)
from .schema import Chat, Message, Product, Side, Status, Structure, TradeTicket

CODE_FOR_MONTH = {v: k for k, v in MONTH_CODES.items()}
OIL = {"BRENT", "WTI"}

SMALL_TALK = [
    "screens are crawling this morning",
    "did you see the OPEC headlines lol",
    "back in 5, grabbing coffee",
    "how was the weekend?",
    "quiet one today",
    "call at 3 still ok?",
    "ha yeah",
    "2 secs, on the phone",
    "market's been all over the place since 10",
    "you going to the drinks on the 12th?",
    "my 6pm flight got cancelled, great",
    "I'm nearly done for the week",
    "not a big deal",
]


@dataclass
class Convo:
    our: str
    cp: str
    rng: random.Random
    msgs: list[Message] = field(default_factory=list)
    clock: int = 8 * 3600 + 30 * 60

    def say(self, who: str, text: str) -> None:
        self.clock += self.rng.randint(4, 95)
        h, rem = divmod(self.clock, 3600)
        m, s = divmod(rem, 60)
        self.msgs.append(Message(ts=f"{h:02d}:{m:02d}:{s:02d}", speaker=who, text=text))

    def noise(self, p: float = 0.35) -> None:
        if self.rng.random() < p:
            self.say(self.rng.choice([self.our, self.cp]), self.rng.choice(SMALL_TALK))


# ---------- formatting helpers ----------


def fmt_product(rng: random.Random, prod: str) -> str:
    alias = rng.choice(PRODUCT_ALIASES[prod])
    return rng.choice([alias, alias.upper(), alias.title()])


def fmt_tenor(rng: random.Random, tenor: str) -> str:
    def one(t: str, style: int) -> str:
        mon, yy = t[:3], t[3:]
        return [mon.title(), mon.lower() + yy, CODE_FOR_MONTH[mon] + yy[-1], f"{mon.title()}-{yy}"][style]

    style = rng.randrange(4)
    if "/" in tenor:
        a, b = tenor.split("/")
        return one(a, style) + rng.choice(["/", "-"]) + one(b, style)
    return one(tenor, style)


def decimals(prod: str) -> int:
    return {"BRENT": 2, "WTI": 2, "GASOIL": 2, "TTF": 3, "HH": 3}[prod]


def fmt_px(prod: str, px: float, spread: bool) -> str:
    s = f"{px:.{decimals(prod)}f}"
    return ("+" + s if px >= 0 else s) if spread else s


def short_px(prod: str, px: float, spread: bool, rng: random.Random) -> str:
    """How a taker refers to a price just quoted: full, or just the last two digits for oil outrights."""
    if prod in OIL and not spread and rng.random() < 0.6:
        return f"{px:.2f}"[-2:]
    return fmt_px(prod, px, spread)


def fmt_vol(rng: random.Random, prod: str, lots: int) -> str:
    opts = [f"{lots} lots", f"{lots}", f"x{lots}"]
    if prod in OIL:
        opts.append(f"{lots}kb")
    if prod == "GASOIL" and lots % 10 == 0:
        opts += [f"{lots // 10}kt"] * 2
    if prod == "TTF":
        opts.append(f"{lots}MW")
    return rng.choice(opts)


def round_tick(x: float, tick: float) -> float:
    return round(round(x / tick) * tick, 6)


# ---------- the deal itself ----------


@dataclass
class Deal:
    prod: str
    tenor: str
    spread: bool
    lots: int
    bid: float
    offer: float


def make_deal(rng: random.Random) -> Deal:
    prod = rng.choice(list(CONTRACT_SPECS))
    spec = CONTRACT_SPECS[prod]
    spread = rng.random() < 0.3
    i = rng.randrange(len(TENORS) - 1)
    tenor = f"{TENORS[i]}/{TENORS[i + 1]}" if spread else TENORS[i]
    mid = curve_price(prod, tenor)
    mid += rng.uniform(-0.3, 0.3) * spec["off_market_abs"]
    width = spec["tick"] * rng.choice([2, 3, 5]) if not spread else spec["tick"] * rng.choice([1, 2, 3])
    bid = round_tick(mid - width / 2, spec["tick"])
    offer = round_tick(bid + width, spec["tick"])
    if prod == "GASOIL":
        lots = rng.choice([10, 20, 30, 50, 80, 100])
    else:
        lots = rng.choice([5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200])
    return Deal(prod, tenor, spread, lots, bid, offer)


def ticket(d: Deal, status: Status, side: Side, price: float, lots: int, cp: str) -> TradeTicket:
    if status != Status.DONE:
        return TradeTicket(status=status)
    return TradeTicket(
        status=status,
        side=side,
        product=Product(d.prod),
        structure=Structure.SPREAD if d.spread else Structure.OUTRIGHT,
        tenor=d.tenor,
        volume_lots=float(lots),
        price=price,
        counterparty_trader=cp,
        counterparty=TRADER_DIRECTORY.get(cp),
    )


def expected_flags(t: TradeTicket) -> list[str]:
    from .validate import validate

    return sorted({f["flag"] for f in validate(t)})


# ---------- conversation building blocks ----------


def open_and_quote(c: Convo, d: Deal, maker: str, taker: str) -> None:
    r = c.rng
    p, t = fmt_product(r, d.prod), fmt_tenor(r, d.tenor)
    kind = " spread" if d.spread and r.random() < 0.5 else ""
    c.say(
        taker,
        r.choice(
            [
                f"morning, where's {p} {t}{kind}?",
                f"u got a price in {p} {t}{kind}?",
                f"{p} {t}{kind} pls",
                f"can I get a 2 way in {t} {p}{kind}",
            ]
        ),
    )
    c.noise(0.2)
    b, o = fmt_px(d.prod, d.bid, d.spread), fmt_px(d.prod, d.offer, d.spread)
    if d.prod in OIL and not d.spread and r.random() < 0.4:
        c.say(maker, f"{b}/{f'{d.offer:.2f}'[-2:]}")
    else:
        c.say(maker, r.choice([f"{b}/{o}", f"{b} at {o}", f"{b} - {o}", f"{b} bid, {o} offered"]))


def take(c: Convo, d: Deal, taker: str, taker_buys: bool, price: float, lots: int) -> None:
    r = c.rng
    v, px = fmt_vol(r, d.prod, lots), short_px(d.prod, price, d.spread, r)
    word = "mine" if taker_buys else "yours"
    verb_full = "pay" if taker_buys else "sell"
    c.say(
        taker,
        r.choice(
            [
                f"{word} at {px} for {v}",
                f"{word} {v} at {px}",
                f"I'll {verb_full} {fmt_px(d.prod, price, d.spread)} for {v}",
                f"{'lift' if taker_buys else 'hit'} {v}",
            ]
        )
        if r.random() < 0.8
        else f"{word} {v}",
    )


def confirm(c: Convo, d: Deal, maker: str, taker_buys: bool, price: float, lots: int) -> None:
    r = c.rng
    p, t = fmt_product(r, d.prod), fmt_tenor(r, d.tenor)
    c.say(
        maker,
        r.choice(
            [
                "done",
                "done, ty",
                "deal",
                f"done {fmt_vol(r, d.prod, lots)} {p} {t} at {fmt_px(d.prod, price, d.spread)}",
                f"agreed, you {'buy' if taker_buys else 'sell'} {lots} at {fmt_px(d.prod, price, d.spread)}",
            ]
        ),
    )


def close(c: Convo) -> None:
    if c.rng.random() < 0.6:
        c.say(c.rng.choice([c.our, c.cp]), c.rng.choice(["ty", "cheers", "thanks, conf to follow", "gl"]))
    c.noise(0.25)


# ---------- scenarios ----------
# Each returns (TradeTicket truth). Our trader may be maker or taker; side is always ours.


def roles(c: Convo):
    """Randomly pick who quotes. Returns (maker, taker, we_are_taker)."""
    if c.rng.random() < 0.6:
        return c.cp, c.our, True
    return c.our, c.cp, False


def our_side(we_are_taker: bool, taker_buys: bool) -> Side:
    we_buy = taker_buys if we_are_taker else not taker_buys
    return Side.BUY if we_buy else Side.SELL


def sc_straight(c: Convo, d: Deal, **_) -> TradeTicket:
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = c.rng.random() < 0.5
    price = d.offer if buys else d.bid
    c.noise(0.15)
    take(c, d, taker, buys, price, d.lots)
    confirm(c, d, maker, buys, price, d.lots)
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), price, d.lots, c.cp)


def sc_negotiated(c: Convo, d: Deal, **_) -> TradeTicket:
    r = c.rng
    tick = CONTRACT_SPECS[d.prod]["tick"]
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    ask = d.offer - 2 * tick if buys else d.bid + 2 * tick
    final = d.offer - tick if buys else d.bid + tick
    ask, final = round_tick(ask, tick), round_tick(final, tick)
    c.say(taker, f"can you do {fmt_px(d.prod, ask, d.spread)}? {r.choice(['', 'for ' + str(d.lots)])}".strip())
    c.say(
        maker,
        r.choice(
            [
                f"{fmt_px(d.prod, final, d.spread)} best",
                f"can't, {fmt_px(d.prod, final, d.spread)} is the best I've got",
            ]
        ),
    )
    c.noise(0.2)
    take(c, d, taker, buys, final, d.lots)
    confirm(c, d, maker, buys, final, d.lots)
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), final, d.lots, c.cp)


def sc_amend_volume(c: Convo, d: Deal, **_) -> TradeTicket:
    r = c.rng
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    price = d.offer if buys else d.bid
    take(c, d, taker, buys, price, d.lots)
    confirm(c, d, maker, buys, price, d.lots)
    new = max(5, d.lots // 2) if d.prod != "GASOIL" else max(10, (d.lots // 20) * 10)
    if new == d.lots:
        new = d.lots + 10
    c.say(
        taker, r.choice([f"sorry, can we make that {new} not {d.lots}?", f"apols - size should be {new}, not {d.lots}"])
    )
    c.say(maker, r.choice([f"ok, amended to {new}", f"fine, {new} it is", f"np, {new} lots"]))
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), price, new, c.cp)


def sc_amend_refused(c: Convo, d: Deal, **_) -> TradeTicket:
    r = c.rng
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    price = d.offer if buys else d.bid
    take(c, d, taker, buys, price, d.lots)
    confirm(c, d, maker, buys, price, d.lots)
    more = d.lots * 2
    c.say(taker, f"any chance of {more} at the same level?")
    c.say(maker, r.choice([f"no sorry, {d.lots} only", f"can't, stick with {d.lots}", "no more there, sorry"]))
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), price, d.lots, c.cp)


def sc_amend_price(c: Convo, d: Deal, **_) -> TradeTicket:
    r = c.rng
    tick = CONTRACT_SPECS[d.prod]["tick"]
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    price = d.offer if buys else d.bid
    take(c, d, taker, buys, price, d.lots)
    confirm(c, d, maker, buys, price, d.lots)
    new = round_tick(price + (tick if buys else -tick), tick)
    c.say(maker, f"apols, screen moved as you clicked - can we do {fmt_px(d.prod, new, d.spread)}?")
    c.say(taker, r.choice(["fine", f"ok {fmt_px(d.prod, new, d.spread)}, done", "grudgingly yes"]))
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), new, d.lots, c.cp)


def sc_cancelled(c: Convo, d: Deal, **_) -> TradeTicket:
    r = c.rng
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    price = d.offer if buys else d.bid
    take(c, d, taker, buys, price, d.lots)
    confirm(c, d, maker, buys, price, d.lots)
    c.noise(0.3)
    c.say(
        taker,
        r.choice(["pls cxl that, wrong book", "cancel that one, my mistake", "need to pull that, risk limit, sorry"]),
    )
    c.say(maker, r.choice(["cxl'd", "ok cancelled", "np, cancelled"]))
    close(c)
    return ticket(d, Status.CANCELLED, our_side(we_take, buys), price, d.lots, c.cp)


def sc_cancel_redo(c: Convo, d: Deal, **_) -> TradeTicket:
    r = c.rng
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    price = d.offer if buys else d.bid
    take(c, d, taker, buys, price, d.lots)
    confirm(c, d, maker, buys, price, d.lots)
    c.say(taker, "cxl that pls, wrong size")
    c.say(maker, "ok cxl")
    new = d.lots + (10 if d.prod == "GASOIL" else 5)
    c.say(taker, f"redo {new} same level?")
    c.say(maker, r.choice(["done", f"done {new}"]))
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), price, new, c.cp)


def sc_cancel_refused(c: Convo, d: Deal, **_) -> TradeTicket:
    """Taker asks to cancel after the deal; maker refuses, so the trade stands."""
    r = c.rng
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    price = d.offer if buys else d.bid
    take(c, d, taker, buys, price, d.lots)
    confirm(c, d, maker, buys, price, d.lots)
    c.say(taker, r.choice(["any chance we can cxl that?", "can I cancel that one?"]))
    c.say(
        maker, r.choice(["no sorry, already hedged it, trade stands", "afraid not, it's done", "no, we're good as is"])
    )
    if r.random() < 0.5:
        c.say(taker, "fair enough")
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), price, d.lots, c.cp)


def sc_discussed(c: Convo, d: Deal, **_) -> TradeTicket:
    r = c.rng
    maker, taker, _ = roles(c)
    open_and_quote(c, d, maker, taker)
    c.noise(0.3)
    end = r.choice(
        [
            [(taker, "too wide for me, ty")],
            [
                (taker, f"would you work {d.lots} at {fmt_px(d.prod, d.bid, d.spread)}?"),
                (maker, "will check and come back"),
            ],
            [(taker, "let me check with my boss"), (taker, "nothing doing for now, thanks")],
            [(taker, "indicative only?"), (maker, "yes indicative"), (taker, "ok ty")],
            [(taker, f"{'mine' if r.random() < 0.5 else 'yours'} if you can improve by a tick"), (maker, "can't, off")],
            [(taker, f"done if you can show {fmt_px(d.prod, d.bid, d.spread)}"), (maker, "no, not there")],
            [
                (taker, f"could we get {d.lots} done at {fmt_px(d.prod, d.offer, d.spread)}?"),
                (maker, "price is gone, sorry"),
            ],
            [(maker, "nothing done in that all morning"), (taker, "ok will leave it")],
            [(taker, f"{'mine' if r.random() < 0.5 else 'yours'}"), (maker, "sorry, just got lifted, off")],
        ]
    )
    for who, text in end:
        c.say(who, text)
    close(c)
    return TradeTicket(status=Status.DISCUSSED)


def sc_fat_finger(c: Convo, d: Deal, **_) -> TradeTicket:
    """Done at a price far from the curve (a typo nobody caught). Book what was agreed; flag it."""
    r = c.rng
    spec = CONTRACT_SPECS[d.prod]
    maker, taker, we_take = roles(c)
    shift = spec["off_market_abs"] * r.choice([2.5, 3, -2.5, -3])
    d.bid, d.offer = round_tick(d.bid + shift, spec["tick"]), round_tick(d.offer + shift, spec["tick"])
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    price = d.offer if buys else d.bid
    take(c, d, taker, buys, price, d.lots)
    confirm(c, d, maker, buys, price, d.lots)
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), price, d.lots, c.cp)


def sc_off_tick(c: Convo, d: Deal, **_) -> TradeTicket:
    r = c.rng
    spec = CONTRACT_SPECS[d.prod]
    maker, taker, we_take = roles(c)
    open_and_quote(c, d, maker, taker)
    buys = r.random() < 0.5
    price = round((d.offer if buys else d.bid) + spec["tick"] / 2, 6)
    px = f"{price:.{decimals(d.prod) + 1}f}"
    word = "mine" if buys else "yours"
    c.say(
        taker,
        r.choice(
            [
                f"{word} at {px}{' for ' + str(d.lots) if r.random() < 0.5 else ''} if you split the tick?",
                f"I'll {'pay' if buys else 'sell'} {px}{' for ' + str(d.lots) if r.random() < 0.5 else ''}, half a tick?",
            ]
        ),
    )
    c.say(maker, r.choice(["ok done", f"done {d.lots}", "fine, done"]))
    if "done" in c.msgs[-1].text and str(d.lots) not in c.msgs[-1].text and str(d.lots) not in c.msgs[-2].text:
        c.say(taker, f"{d.lots} lots")
        c.say(maker, "yep")
    close(c)
    return ticket(d, Status.DONE, our_side(we_take, buys), price, d.lots, c.cp)


SCENARIOS = {
    "straight": (sc_straight, 26),
    "negotiated": (sc_negotiated, 12),
    "amend_volume": (sc_amend_volume, 8),
    "amend_refused": (sc_amend_refused, 6),
    "amend_price": (sc_amend_price, 6),
    "cancelled": (sc_cancelled, 9),
    "cancel_refused": (sc_cancel_refused, 5),
    "cancel_redo": (sc_cancel_redo, 6),
    "discussed": (sc_discussed, 20),
    "fat_finger": (sc_fat_finger, 7),
    "off_tick": (sc_off_tick, 5),
}


def pick_counterparty(rng: random.Random) -> str:
    x = rng.random()
    if x < 0.07:
        return rng.choice(UNKNOWN_HANDLES)
    if x < 0.13:
        return "m.novak_ost"  # suspended counterparty
    active = [h for h, code in TRADER_DIRECTORY.items() if COUNTERPARTIES[code]["status"] == "active"]
    return rng.choice(active)


def generate(n: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    names, weights = zip(*[(k, w) for k, (_, w) in SCENARIOS.items()])
    out = []
    for i in range(n):
        name = rng.choices(names, weights)[0]
        c = Convo(our=rng.choice(OUR_TRADERS), cp=pick_counterparty(rng), rng=rng)
        c.noise(0.4)
        truth = SCENARIOS[name][0](c, make_deal(rng))
        chat = Chat(chat_id=f"c{seed}-{i:04d}", trade_date=TRADE_DATE, our_trader=c.our, messages=c.msgs)
        out.append(
            {
                "scenario": name,
                "chat": chat.model_dump(mode="json"),
                "truth": truth.model_dump(mode="json"),
                "expected_flags": expected_flags(truth),
            }
        )
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=150)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="data/test_set.jsonl")
    a = ap.parse_args()
    rows = generate(a.n, a.seed)
    with open(a.out, "w") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    print(f"wrote {len(rows)} chats to {a.out}")


if __name__ == "__main__":
    main()

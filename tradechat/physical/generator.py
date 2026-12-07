"""Synthetic physical cargo negotiations (chat + recap email) with the correct terms.

Each thread is a negotiation between our trader and a counterparty, written the way these
deals are done: an offer, a counter on the differential, agreement, and usually a recap
email listing the terms. The traps are the ones that cause real disputes:

- the recap contradicts what was agreed in chat (the chat terms stand; flag the mismatch)
- the laycan is moved in chat after the recap was sent
- "done subject to credit / vessel approval": lifted, failed, or still open at the end
- negotiations that never close
- a differential agreed far from the market
- shorthand: 600kb, 30kt, +55c, 2-1-2, BL+30, sellers opt, distractor dates in small talk

Usage: python -m tradechat.physical.generator --n 120 --seed 21 --out data/physical_test.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import timedelta

from ..refdata import COUNTERPARTIES, TRADER_DIRECTORY, UNKNOWN_HANDLES
from .refdata import BENCHMARKS, DISCHARGE_PORTS, GRADES, GTCS, OUR_COMPANY, SECURITY_WORDS, TRADE_DATE
from .schema import (
    BLWindow,
    DealStatus,
    FixedRange,
    Incoterm,
    MonthAverage,
    PhysicalDeal,
    PriceFormula,
    QtyUnit,
    Side,
    Thread,
    ThreadMessage,
    TolOption,
)

MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
MONTH_NAMES = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
OUR_TRADERS = ["jfox", "e.hart"]
UNKNOWN_COMPANY = "Brightwater Oil DMCC"
SMALL_TALK = [
    "morning",
    "busy one today",
    "ha yes",
    "2 mins, on a call",
    "screens are a mess this morning",
    "fyi Hound Point berth looks congested 8-10 Jan",
    "our ops team are out until the 9th",
    "did you see the freight numbers",
    "will be in Geneva on the 15th if you're around",
]


# ---------------------------------------------------------------- terms


def round_to(x: float, step: float) -> float:
    return round(round(x / step) * step, 4)


def make_terms(rng: random.Random, cp: str, off_market: bool = False) -> PhysicalDeal:
    grade = rng.choice(list(GRADES))
    g = GRADES[grade]
    unit = QtyUnit(g["unit"])
    qty = (
        g["typical_qty"] * rng.choice([1, 1, 1, 0.5, 1.5])
        if unit == QtyUnit.BBL
        else g["typical_qty"] * rng.choice([1, 1, 0.5, 1.5, 2])
    )
    side = rng.choice([Side.BUY, Side.SELL])

    if g["load_ports"] and rng.random() < 0.6:
        inco, load, disch = Incoterm.FOB, rng.choice(g["load_ports"]), None
    else:
        inco, load, disch = rng.choice([Incoterm.CIF, Incoterm.DES]), None, rng.choice(DISCHARGE_PORTS)

    start = TRADE_DATE + timedelta(days=rng.randint(20, 70))
    end = start + timedelta(days=rng.choice([1, 2, 2, 4]))

    step = 0.05 if unit == QtyUnit.BBL else 0.25
    diff = round_to(g["market_diff"] + rng.uniform(-0.4, 0.4) * g["diff_limit"], step)
    if off_market:
        diff = round_to(g["market_diff"] + rng.choice([-1, 1]) * g["diff_limit"] * rng.uniform(1.6, 2.4), step)

    w = rng.random()
    if w < 0.55:
        window = rng.choice(
            [
                BLWindow(quotes_before=2, include_bl=True, quotes_after=2),
                BLWindow(quotes_before=0, include_bl=True, quotes_after=4),
                BLWindow(quotes_before=0, include_bl=False, quotes_after=5),
            ]
        )
    elif w < 0.8:
        ps = start - timedelta(days=rng.randint(0, 5))
        window = FixedRange(start=ps, end=ps + timedelta(days=rng.choice([4, 9, 10])))
    else:
        window = MonthAverage(month=f"{MON[start.month - 1]}{str(start.year)[2:]}")

    return PhysicalDeal(
        status=DealStatus.AGREED,
        side=side,
        counterparty_trader=cp,
        counterparty=TRADER_DIRECTORY.get(cp),
        grade=grade,
        quantity=float(qty),
        quantity_unit=unit,
        tolerance_pct=float(rng.choice([5, 5, 10, 2])),
        tolerance_option=rng.choice([TolOption.BUYER, TolOption.SELLER]),
        incoterm=inco,
        load_port=load,
        discharge_port=disch,
        laycan_start=start,
        laycan_end=end,
        price=PriceFormula(benchmark=g["benchmark"], window=window, differential=diff, per=unit),
        payment_days=rng.choice([30, 30, 15, 5]),
        security=rng.choice(["LC", "LC", "SBLC", "OPEN"]),
        gtc=rng.choice(GTCS),
        law=rng.choice(["English", "English", "New York"]),
    )


# ---------------------------------------------------------------- how traders write each term


def t_qty(rng, d: PhysicalDeal) -> str:
    q = int(d.quantity)
    if d.quantity_unit == QtyUnit.BBL:
        return rng.choice([f"{q // 1000}kb", f"{q:,} bbl", f"{q / 1e6:g}mb" if q >= 1_000_000 else f"{q // 1000} kb"])
    return rng.choice([f"{q // 1000}kt", f"{q:,} mt", f"{q // 1000}k mt"])


def t_tol(rng, d: PhysicalDeal) -> str:
    who = d.tolerance_option.value
    pct = f"{d.tolerance_pct:g}%"
    return rng.choice([f"+/-{pct} {who}s opt", f"+/- {pct} in {who}'s option", f"{pct} more or less at {who}'s option"])


def t_basis(rng, d: PhysicalDeal) -> str:
    port = d.load_port or d.discharge_port
    return f"{d.incoterm.value} {port}"


def t_laycan(rng, d: PhysicalDeal) -> str:
    s, e = d.laycan_start, d.laycan_end
    m = MONTH_NAMES[s.month - 1]
    if s.month != e.month:
        return f"{s.day} {m[:3]} - {e.day} {MONTH_NAMES[e.month - 1][:3]}"
    return rng.choice([f"{s.day}-{e.day} {m[:3]}", f"{m[:3]} {s.day}-{e.day}", f"{s.day}/{e.day} {m}"])


def t_diff(rng, d: PhysicalDeal, diff: float | None = None) -> str:
    x = d.price.differential if diff is None else diff
    sign = "+" if x >= 0 else "-"
    if d.quantity_unit == QtyUnit.BBL:
        if rng.random() < 0.25 and abs(x) < 1:
            return f"{sign}{round(abs(x) * 100)}c"
        return f"{sign}{abs(x):.2f}"
    return f"{sign}{abs(x):.2f} $/mt"


def t_bench(rng, d: PhysicalDeal) -> str:
    return {
        "DATED_BRENT": rng.choice(["Dated", "Dated Brent", "DTD"]),
        "PLATTS_CIF_NWE_ULSD": rng.choice(["Platts CIF NWE ULSD", "CIF NWE 10ppm"]),
        "PLATTS_CIF_NWE_FO1": rng.choice(["Platts CIF NWE 1% FO", "CIF NWE 1.0% fuel"]),
    }[d.price.benchmark]


def t_window(rng, d: PhysicalDeal) -> str:
    w = d.price.window
    if w.kind == "bl_window":
        if w.include_bl:
            code = f"{w.quotes_before}-1-{w.quotes_after}"
            return rng.choice(
                [f"{code} around BL", f"{code} BL", f"{w.quotes_before + 1 + w.quotes_after} quotes {code} around BL"]
            )
        return rng.choice([f"{w.quotes_after} quotes after BL", f"{w.quotes_after} days post BL (BL excluded)"])
    if w.kind == "fixed_range":
        m = MONTH_NAMES[w.start.month - 1][:3]
        if w.start.month == w.end.month:
            return rng.choice(
                [f"fixed pricing {w.start.day}-{w.end.day} {m}", f"priced {m} {w.start.day}-{w.end.day} fixed dates"]
            )
        return f"fixed pricing {w.start.day} {m} - {w.end.day} {MONTH_NAMES[w.end.month - 1][:3]}"
    mi = MON.index(w.month[:3])
    return rng.choice(
        [f"{MONTH_NAMES[mi][:3]} avg", f"average of {MONTH_NAMES[mi]}", f"full month {MONTH_NAMES[mi][:3]} average"]
    )


def t_pay(rng, d: PhysicalDeal) -> str:
    sec = {"LC": rng.choice(["LC", "documentary LC"]), "SBLC": "SBLC", "OPEN": "open credit"}[d.security]
    pay = rng.choice([f"BL+{d.payment_days}", f"{d.payment_days} days after BL", f"{d.payment_days}d post BL"])
    law = "English law" if d.law == "English" else rng.choice(["NY law", "New York law"])
    return f"{pay}, {sec}, {d.gtc}, {law}"


# ---------------------------------------------------------------- recap email (semi-structured)


def recap_text(d: PhysicalDeal, cp_company: str, rng) -> str:
    buyer, seller = (OUR_COMPANY, cp_company) if d.side == Side.BUY else (cp_company, OUR_COMPANY)
    g = GRADES[d.grade]
    q = f"{int(d.quantity):,} {d.quantity_unit.value}"
    tol = f"+/- {d.tolerance_pct:g}% in {d.tolerance_option.value.title()}'s option"
    port = d.load_port or d.discharge_port
    lay = (
        f"{d.laycan_start.day}-{d.laycan_end.day} {MONTH_NAMES[d.laycan_start.month - 1]} {d.laycan_start.year}"
        if d.laycan_start.month == d.laycan_end.month
        else f"{d.laycan_start.day} {MONTH_NAMES[d.laycan_start.month - 1]} - {d.laycan_end.day} {MONTH_NAMES[d.laycan_end.month - 1]} {d.laycan_end.year}"
    )
    x = d.price.differential
    price = f"{BENCHMARKS[d.price.benchmark]['name']} {'+' if x >= 0 else '-'} USD {abs(x):.2f}/{d.price.per.value}"
    w = d.price.window
    if w.kind == "bl_window":
        if w.include_bl:
            period = f"Average of {w.quotes_before + 1 + w.quotes_after} quotations, {w.quotes_before}-1-{w.quotes_after} around BL date (BL = day 0)"
        else:
            period = f"Average of {w.quotes_after} quotations after BL date (BL excluded)"
    elif w.kind == "fixed_range":
        period = f"Fixed {w.start.isoformat()} to {w.end.isoformat()} (both dates included)"
    else:
        mi = MON.index(w.month[:3])
        period = f"Monthly average {MONTH_NAMES[mi]} 20{w.month[3:]}"
    lines = [
        rng.choice(
            [
                "Pls find recap below as agreed:",
                "Recap of our deal today:",
                "Further to our conversation, recap as follows:",
            ]
        ),
        "",
        f"Seller: {seller}",
        f"Buyer: {buyer}",
        f"Product: {g['name']}",
        f"Quantity: {q} {tol}",
        f"Delivery: {d.incoterm.value} {port}",
        f"Laycan: {lay}",
        f"Price: {price}",
        f"Pricing period: {period}",
        f"Payment: {d.payment_days} days after BL date",
        f"Security: {SECURITY_WORDS[d.security]}",
        f"GTCs: {d.gtc}",
        f"Law: {d.law}",
        "",
        "Pls confirm.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- conversation helpers


class Conv:
    def __init__(self, rng, our, cp):
        self.rng, self.our, self.cp, self.msgs = rng, our, cp, []
        self.clock = 8 * 3600 + rng.randint(0, 3600)

    def say(self, who, text, channel="chat"):
        self.clock += self.rng.randint(20, 900)
        h, r = divmod(self.clock, 3600)
        self.msgs.append(ThreadMessage(ts=f"{h:02d}:{r // 60:02d}", channel=channel, speaker=who, text=text))

    def noise(self, p=0.3):
        if self.rng.random() < p:
            self.say(self.rng.choice([self.our, self.cp]), self.rng.choice(SMALL_TALK))


def negotiate(c: Conv, d: PhysicalDeal, agreed_word: str | None = "done") -> None:
    """Seller offers, buyer counters on the differential, they meet at the deal's differential."""
    rng = c.rng
    seller, buyer = (c.cp, c.our) if d.side == Side.BUY else (c.our, c.cp)
    g = GRADES[d.grade]
    step = 0.05 if d.quantity_unit == QtyUnit.BBL else 0.25
    first = round_to(d.price.differential + rng.choice([2, 3, 4]) * step, step)
    counter = round_to(d.price.differential - rng.choice([2, 3]) * step, step)
    c.noise()
    c.say(
        seller,
        rng.choice(
            [
                f"have a {g['name']} cargo to place: {t_qty(rng, d)} {t_tol(rng, d)}, {t_basis(rng, d)}, laycan {t_laycan(rng, d)}",
                f"offering {t_qty(rng, d)} {g['name']} {t_basis(rng, d)} {t_laycan(rng, d)} laycan, {t_tol(rng, d)}",
            ]
        ),
    )
    c.say(seller, f"{t_bench(rng, d)} {t_diff(rng, d, first)}, {t_window(rng, d)}")
    c.noise(0.25)
    c.say(
        buyer,
        rng.choice(
            [
                f"interested but that's rich. {t_diff(rng, d, counter)}?",
                f"can bid {t_diff(rng, d, counter)}",
                f"{t_diff(rng, d, counter)} works for us",
            ]
        ),
    )
    c.say(seller, rng.choice([f"can't go there. meet at {t_diff(rng, d)}?", f"{t_diff(rng, d)} best"]))
    if agreed_word:
        c.say(buyer, f"{agreed_word} at {t_diff(rng, d)}. terms: {t_pay(rng, d)}")


def cp_company(cp: str) -> str:
    code = TRADER_DIRECTORY.get(cp)
    return COUNTERPARTIES[code]["name"] if code else UNKNOWN_COMPANY


def recap_sender(c: Conv, d: PhysicalDeal) -> str:
    return c.cp if d.side == Side.BUY else c.our  # the seller usually recaps


def send_recap(c: Conv, d: PhysicalDeal) -> None:
    c.say(recap_sender(c, d), recap_text(d, cp_company(c.cp), c.rng), channel="email")


# ---------------------------------------------------------------- scenarios -> (truth deal, mismatched fields)


def sc_clean_recap(c, d):
    negotiate(c, d)
    c.say(recap_sender(c, d), "confirmed, recap to follow")
    send_recap(c, d)
    return d, []


def sc_chat_only(c, d):
    negotiate(c, d)
    seller = c.cp if d.side == Side.BUY else c.our
    c.say(seller, rng_pick(c, ["confirmed", "agreed, thanks", "deal, ty"]))
    return d, []


def rng_pick(c, xs):
    return c.rng.choice(xs)


def sc_recap_mismatch(c, d):
    negotiate(c, d)
    c.say(recap_sender(c, d), "confirmed, recap to follow")
    field = c.rng.choice(["differential", "laycan", "tolerance_option", "payment_days"])
    wrong = d.model_copy(deep=True)
    step = 0.05 if d.quantity_unit == QtyUnit.BBL else 0.25
    if field == "differential":
        wrong.price.differential = round_to(d.price.differential + c.rng.choice([1, 2, -1]) * step * 2, step)
        mism = ["price"]
    elif field == "laycan":
        shift = timedelta(days=c.rng.choice([1, 2, -1]))
        wrong.laycan_start, wrong.laycan_end = d.laycan_start + shift, d.laycan_end + shift
        mism = ["laycan_start", "laycan_end"]
    elif field == "tolerance_option":
        wrong.tolerance_option = TolOption.SELLER if d.tolerance_option == TolOption.BUYER else TolOption.BUYER
        mism = ["tolerance_option"]
    else:
        wrong.payment_days = d.payment_days + c.rng.choice([5, 15])
        mism = ["payment_days"]
    send_recap(c, wrong)
    return d, mism


def sc_laycan_moved(c, d):
    old = d.model_copy(deep=True)
    negotiate(c, d)
    c.say(recap_sender(c, d), "confirmed, recap to follow")
    send_recap(c, old)
    shift = timedelta(days=c.rng.choice([2, 3, 5]))
    d.laycan_start, d.laycan_end = d.laycan_start + shift, d.laycan_end + shift
    asker = c.our if c.rng.random() < 0.5 else c.cp
    other = c.cp if asker == c.our else c.our
    c.say(asker, f"one change - can we move laycan to {t_laycan(c.rng, d)}? terminal slot moved")
    c.say(other, c.rng.choice(["ok agreed, everything else as per recap", "fine, agreed. rest unchanged"]))
    return d, ["laycan_start", "laycan_end"]


def sc_subject_lifted(c, d):
    negotiate(c, d, agreed_word="done subject to credit approval")
    c.noise(0.4)
    c.say(
        c.our if d.side == Side.BUY else c.cp, c.rng.choice(["credit approved, subs lifted", "credit ok - we're firm"])
    )
    send_recap(c, d)
    return d, []


def sc_subject_failed(c, d):
    negotiate(
        c, d, agreed_word=c.rng.choice(["done subject to credit approval", "ok subject to vessel acceptance, done"])
    )
    c.noise(0.4)
    c.say(
        c.our if d.side == Side.BUY else c.cp,
        c.rng.choice(["credit didn't approve, sorry we have to pass", "vessel not accepted, we're out. apologies"]),
    )
    return PhysicalDeal(status=DealStatus.NOT_AGREED), []


def sc_subject_open(c, d):
    negotiate(c, d, agreed_word="done subject to credit approval")
    c.say(c.cp if d.side == Side.BUY else c.our, c.rng.choice(["ok, let us know", "fine, waiting on you"]))
    c.noise(0.4)
    return d.model_copy(update={"status": DealStatus.SUBJECT}), []


def sc_not_agreed(c, d):
    negotiate(c, d, agreed_word=None)
    buyer = c.our if d.side == Side.BUY else c.cp
    c.say(
        buyer,
        c.rng.choice(["too far apart, we'll pass", "can't make that work, thanks anyway", "let me come back to you"]),
    )
    c.noise(0.3)
    return PhysicalDeal(status=DealStatus.NOT_AGREED), []


SCENARIOS = {
    "clean_recap": (sc_clean_recap, 26, False),
    "chat_only": (sc_chat_only, 14, False),
    "recap_mismatch": (sc_recap_mismatch, 14, False),
    "laycan_moved": (sc_laycan_moved, 8, False),
    "subject_lifted": (sc_subject_lifted, 8, False),
    "subject_failed": (sc_subject_failed, 8, False),
    "subject_open": (sc_subject_open, 7, False),
    "not_agreed": (sc_not_agreed, 8, False),
    "off_market": (sc_clean_recap, 7, True),
}


def pick_cp(rng) -> str:
    x = rng.random()
    if x < 0.07:
        return rng.choice(UNKNOWN_HANDLES)
    if x < 0.12:
        return "m.novak_ost"
    return rng.choice([h for h, c in TRADER_DIRECTORY.items() if COUNTERPARTIES[c]["status"] == "active"])


def generate(n: int, seed: int) -> list[dict]:
    from .validate import validate_deal

    rng = random.Random(seed)
    names, weights = zip(*[(k, v[1]) for k, v in SCENARIOS.items()])
    rows = []
    for i in range(n):
        name = rng.choices(names, weights)[0]
        fn, _, off = SCENARIOS[name]
        cp = pick_cp(rng)
        c = Conv(rng, rng.choice(OUR_TRADERS), cp)
        truth, mism = fn(c, make_terms(rng, cp, off_market=off))
        thread = Thread(
            thread_id=f"p{seed}-{i:04d}",
            trade_date=TRADE_DATE,
            our_trader=c.our,
            our_company=OUR_COMPANY,
            messages=c.msgs,
        )
        flags = sorted({f["flag"] for f in validate_deal(truth)} | ({"RECAP_MISMATCH"} if mism else set()))
        rows.append(
            {
                "scenario": name,
                "thread": thread.model_dump(mode="json"),
                "truth": truth.model_dump(mode="json"),
                "recap_mismatch_fields": mism,
                "expected_flags": flags,
            }
        )
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--seed", type=int, default=21)
    ap.add_argument("--out", default="data/physical_test.jsonl")
    a = ap.parse_args()
    rows = generate(a.n, a.seed)
    with open(a.out, "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(f"wrote {len(rows)} threads to {a.out}")


if __name__ == "__main__":
    main()

"""Two ways to turn swap trade text into the hackathon's 17 fields.

``Baseline`` is CompatibL's own one-step solution: their prompt, word for word, one call, JSON
pulled out of the reply, then their clean-up of numbers and dates.

``Ours`` applies this project's approach to the same problem:

1. The model *reads*, it doesn't convert. It returns each leg as "who pays it" plus the exact
   words the text uses (``"three point five percent"``, ``"semi-annual"``, ``"¥5bn"``), under a
   schema Pydantic validates. A ``direction`` sentence comes first so the model settles who pays
   fixed before filling the legs.
2. Every quoted value must appear in the text. Anything that doesn't is dropped, so the model
   can't invent a currency, a year or an index that isn't there.
3. Plain code does every conversion: words and suffixes to numbers, % to percent, bp to basis
   points, frequency words to months, dates to ISO (and never adds a missing year), currency
   words and symbols to ISO codes, and "we pay / they pay" to the pay and receive legs.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from .score import DATA, FIELDS, Output, iso_date, number_text, parse_number, words_to_number

# ---------- shared model plumbing ----------


def make_agent(output_type: Any, instructions: str | None = None, model: Any = None) -> Any:
    """Build a Pydantic AI agent on the configured model at temperature 0."""
    from pydantic_ai import Agent
    from pydantic_ai.models.google import GoogleModelSettings

    from tradechat.settings import settings
    from tradechat.tagging import pydantic_ai_model

    cfg = settings()
    model_settings = GoogleModelSettings(temperature=0, timeout=cfg.timeout)
    if cfg.thinking_budget is not None:
        model_settings["google_thinking_config"] = {"thinking_budget": cfg.thinking_budget}
    return Agent(
        model if model is not None else pydantic_ai_model(cfg.model),
        output_type=output_type,
        instructions=instructions,
        model_settings=model_settings,
        retries=2,
    )


async def call_with_retry(agent: Any, prompt: str) -> Any:
    """Run the agent once, waiting on rate limits (not on the daily quota)."""
    from tradechat.coordination import rate_limiter
    from tradechat.mcp_agent import _is_daily_quota, _is_rate_limit
    from tradechat.settings import settings

    cfg = settings()
    limiter = rate_limiter(cfg.model, cfg.rpm) if cfg.rpm > 0 else None
    for attempt in range(cfg.max_retries + 1):
        if limiter is not None:
            await limiter.aacquire()
        try:
            return (await agent.run(prompt)).output
        except Exception as e:
            if not _is_rate_limit(e) or _is_daily_quota(e) or attempt == cfg.max_retries:
                raise
            await asyncio.sleep(cfg.retry_wait * (attempt + 1))
    raise AssertionError("unreachable")  # pragma: no cover


# ---------- CompatibL's baseline ----------

BASELINE_PROMPT = (DATA / "baseline_prompt.txt").read_text(encoding="utf-8")
DATE_FIELDS = ("effective_date", "maturity_date")
TEXT_FIELDS = (
    "pay_leg_ccy",
    "pay_leg_basis",
    "pay_leg_float_index",
    "rec_leg_ccy",
    "rec_leg_basis",
    "rec_leg_float_index",
)


def extract_json(text: str) -> dict[str, Any] | None:
    """Their RetrieverUtil.extract_json: the outermost {...} in the reply."""
    m = re.search(r"({.*})", text, re.DOTALL)
    if m is None:
        return None
    try:
        out = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    return out if isinstance(out, dict) else None


def baseline_fields(reply: str) -> Output:
    """Their OneStepSolution.score_output clean-up of the model's JSON."""
    data = extract_json(reply) or {}
    out: Output = dict.fromkeys(FIELDS)
    for f in FIELDS:
        v = data.get(f)
        if v is None:
            continue
        if f in DATE_FIELDS:
            out[f] = iso_date(str(v)) or f"error: can't parse date {v!r}"
        elif f in TEXT_FIELDS:
            out[f] = v if isinstance(v, str) else None
        elif isinstance(v, int | float):
            out[f] = number_text(float(v))
        else:
            n = parse_number(str(v))
            out[f] = number_text(n) if n is not None else f"error: can't parse number {v!r}"
    return out


class Baseline:
    """CompatibL's GptOneStep solution, run on our model."""

    name = "compatibl_one_step"

    def __init__(self, model: Any = None):
        self._agent = make_agent(str, model=model)

    async def extract(self, text: str) -> Output:
        """One call with their prompt, then their clean-up."""
        reply = await call_with_retry(self._agent, BASELINE_PROMPT.format(input_text=text))
        return baseline_fields(reply)


# ---------- ours ----------


class LegReading(BaseModel):
    """One leg, in the text's own words."""

    payer: Literal["we", "they"] = Field(description="Who pays this leg, from our side (we = us / the bank).")
    rate_type: Literal["fixed", "float", "unknown"]
    currency: str | None = Field(None, description="Currency word, code or symbol the text ties to THIS leg.")
    fixed_rate: str | None = Field(None, description='Exact words of the fixed rate, e.g. "3.45%".')
    float_index: str | None = Field(None, description='Exact words of the index, e.g. "6M Term SOFR".')
    spread: str | None = Field(None, description='Exact words of the spread, e.g. "plus twenty basis points".')
    frequency: str | None = Field(None, description='Exact words, e.g. "semi-annual", "quarterly".')
    day_count: str | None = Field(None, description='Exact words, e.g. "act/360".')
    notional: str | None = Field(None, description='Exact words, e.g. "10m", "$100mm", "¥5bn".')


class SwapReading(BaseModel):
    """What the trader's text says, before any conversion."""

    direction: str = Field(
        description="One short sentence: which words say who pays the fixed rate (or each currency)."
    )
    legs: list[LegReading] = Field(description="Exactly two legs: the one we pay and the one they pay.")
    effective_date: str | None = Field(None, description="Exact words of the start / effective date.")
    maturity_date: str | None = Field(None, description="Exact words of a calendar maturity date (not a tenor).")
    tenor: str | None = Field(None, description='Exact words of the tenor or term in years, e.g. "10y", "2-year".')


PROMPT = """\
You read interest rate swap trades written by traders and report what the text says, leg by leg.
Quote the text's own words for every value; do not convert, calculate or complete anything.
Leave a value empty (null) when the text does not state it.

Whose side:
- "we", "us", "our", "the bank" are our side; "client", "counterparty", "they" are the other side.
- "Client pays X" means we receive X; "client receives X" means we pay X.
- Market convention: buying / being long / a payer swap means we pay fixed;
  selling / being short / a receiver swap means we receive fixed.
- "Paying X, receiving Y" with no subject is from our side.

Which leg a detail belongs to:
- Attach currency, rate, index, spread, frequency, day count and notional to the leg the text attaches it to.
- "Both legs ..." applies to both legs.
- A notional stated once applies to both legs, unless the legs are in different currencies:
  then it belongs only to the leg in the notional's currency.
- Give a leg a currency only if the text names a currency for that leg (e.g. "we pay USD fixed",
  "client pays 2.3% USD", "receiving JPY"). Do not take it from the index name, a product
  description, or a currency symbol on the notional.
- A spread belongs to the leg it follows ("pay SOFR plus 20bp"); a spread given on its own
  belongs to the leg named last before it.
- For a swap named after an index ("SOFR swap"), the floating leg's index is that name.
  Otherwise give an index only if the text states one.
- A fixed rate given for the trade ("swap at 2.90%") belongs to the fixed leg.
- Do not work out a payment frequency from an index tenor (e.g. "1-month SOFR").

Dates and tenor:
- Effective date: words like "start date", "effective", "starting".
- Maturity date only when a calendar date is given; "10y maturity" is a tenor.
"""

_FREQ_MONTHS = {
    "monthly": 1,
    "quarterly": 3,
    "semi-annual": 6,
    "semiannual": 6,
    "semi annual": 6,
    "semi-annually": 6,
    "semiannually": 6,
    "half-yearly": 6,
    "annual": 12,
    "annually": 12,
    "yearly": 12,
}
_CCY_WORDS = {
    "$": "USD",
    "dollar": "USD",
    "dollars": "USD",
    "€": "EUR",
    "euro": "EUR",
    "euros": "EUR",
    "¥": "JPY",
    "yen": "JPY",
    "£": "GBP",
    "sterling": "GBP",
    "pound": "GBP",
    "pounds": "GBP",
    "chf": "CHF",
    "franc": "CHF",
}
ISO_CCYS = set("USD EUR JPY GBP CHF CAD AUD NZD SEK NOK DKK CNY CNH HKD SGD MXN BRL ZAR INR KRW PLN CZK HUF".split())
_TENOR_RE = re.compile(r"\b(\d+(?:\.\d+)?|[a-z]+)\s*-?\s*(?:y|yr|yrs|year|years)\b", re.I)
_NUMBER_WORDS = set(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand "
    "million billion point".split()
)
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def quoted(value: str | None, text: str) -> str | None:
    """Return the value if the text contains it (ignoring case and spacing), else None."""
    if value is None or not value.strip():
        return None
    return value.strip() if _norm(value) in _norm(text) else None


def currency_code(words: str | None) -> str | None:
    """ISO code from "USD", "usd", "$", "yen", "¥5bn" etc."""
    if not words:
        return None
    for token in re.findall(r"[A-Za-z]+", words):
        if token.upper() in ISO_CCYS:
            return token.upper()
    low = words.lower()
    for k, code in _CCY_WORDS.items():
        if k in low:
            return code
    return None


def first_number(words: str) -> float | None:
    """Find the first number in the words, in digits ("3.45%") or words ("plus twenty basis points")."""
    m = re.search(r"\d+(?:\.\d+)?", words)
    if m:
        return float(m.group())
    run = [w for w in re.findall(r"[a-z]+", words.lower().replace("-", " ")) if w in _NUMBER_WORDS]
    return words_to_number(" ".join(run)) if run else None


def rate_pct(words: str | None) -> str | None:
    """'3.45%', '3.5', 'three point five percent' -> '3.45' / '3.5'."""
    return number_text(first_number(words)) if words else None


def spread_bp(words: str | None) -> str | None:
    """'plus 32bps', 'plus twenty basis points', '+0.25%' -> basis points."""
    if not words:
        return None
    value = first_number(words)
    if value is None:
        return None
    if "%" in words or "percent" in words.lower():
        value *= 100
    return number_text(value)


def notional(words: str | None) -> str | None:
    """'$100mm', '¥5bn', '10m', 'USD 25 million' -> a plain number."""
    if not words:
        return None
    s = re.sub(r"[^\d.,a-z ]", "", words.lower())
    s = re.sub(r"\b(usd|eur|jpy|gbp|chf|notional|of)\b", "", s).strip()
    s = re.sub(r"(\d)\s+(k|m|mm|bn|thousand|million|millions|billion|billions)\b", r"\1\2", s)
    return number_text(parse_number(s))


def freq_months(words: str | None) -> str | None:
    """'semi-annual' -> '6'; 'every 3 months' -> '3'."""
    if not words:
        return None
    low = _norm(words)
    for k, v in _FREQ_MONTHS.items():
        if k in low:
            return str(v)
    m = re.search(r"(\d+)\s*(?:m\b|mo|month)", low)
    return m.group(1) if m else None


def tenor_years(words: str | None) -> str | None:
    """'10y', '10-year', '2 years', 'ten years' -> whole years."""
    if not words:
        return None
    for m in _TENOR_RE.finditer(words):
        n = parse_number(m.group(1))
        if n is not None:
            return number_text(n)
    return None


def date_iso(words: str | None) -> str | None:
    """ISO date, only if the words include a year: never invent one."""
    if not words or not _YEAR_RE.search(words):
        return None
    return iso_date(re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", words))


def to_fields(reading: SwapReading, text: str) -> Output:
    """Check every quote against the text, convert it, and lay the legs out as pay and receive."""
    out: Output = dict.fromkeys(FIELDS)
    out["effective_date"] = date_iso(quoted(reading.effective_date, text))
    out["maturity_date"] = date_iso(quoted(reading.maturity_date, text))
    out["tenor_years"] = tenor_years(quoted(reading.tenor, text))
    seen: set[str] = set()
    for leg in reading.legs:
        side = "pay" if leg.payer == "we" else "rec"
        if side in seen:  # two legs claiming the same side: keep the first, it's the model's main reading
            continue
        seen.add(side)
        out[f"{side}_leg_ccy"] = currency_code(quoted(leg.currency, text))
        out[f"{side}_leg_notional"] = notional(quoted(leg.notional, text))
        out[f"{side}_leg_freq_months"] = freq_months(quoted(leg.frequency, text))
        out[f"{side}_leg_basis"] = quoted(leg.day_count, text)
        out[f"{side}_leg_float_index"] = quoted(leg.float_index, text)
        out[f"{side}_leg_float_spread_bp"] = spread_bp(quoted(leg.spread, text))
        out[f"{side}_leg_fixed_rate_pct"] = rate_pct(quoted(leg.fixed_rate, text))
    return out


class Ours:
    """Read with a typed schema, check every quote, convert in code."""

    name = "ours"

    def __init__(self, model: Any = None):
        self._agent = make_agent(SwapReading, instructions=PROMPT, model=model)

    async def extract(self, text: str) -> Output:
        """One call, then quote checks and conversion."""
        reading = await call_with_retry(self._agent, f"Trade text:\n'''\n{text}\n'''")
        return to_fields(reading, text)

"""What each review flag means, in words a reviewer reads at a glance.

One place for the wording, used by the review screen (via GET /v1/flags) so the API, the
screen and the docs never drift apart. A test checks that every flag the validators can raise
has an entry here.
"""

from __future__ import annotations

FLAG_TEXT: dict[str, str] = {
    # futures tickets
    "MISSING_FIELD": "A term the ticket needs is missing; check the chat and fill it in.",
    "INVALID_TENOR": "The delivery month isn't one this product trades.",
    "OFF_TICK": "The price isn't a whole number of ticks; likely misread.",
    "OFF_MARKET": "The price is far from today's market for that month.",
    "UNKNOWN_COUNTERPARTY": "The other trader doesn't map to a known legal entity.",
    "COUNTERPARTY_SUSPENDED": "This counterparty is suspended; don't confirm without credit sign-off.",
    # physical deals: terms
    "SUBJECT_OPEN": "Agreed 'subject to' a condition that hasn't been lifted; not firm yet.",
    "LAYCAN_ORDER": "The loading window ends before it starts.",
    "LAYCAN_WIDE": "The loading window is wider than usual for a cargo.",
    "LAYCAN_PAST": "The loading window has already started.",
    "UNKNOWN_GRADE": "The crude grade isn't in reference data.",
    "QUANTITY_UNIT": "Quantity is in the wrong unit for this grade (barrels vs tonnes).",
    "QUANTITY_SIZE": "Cargo size is unusual for this grade.",
    "BENCHMARK": "Priced off a different benchmark from the one this grade normally uses.",
    "OFF_MARKET_DIFF": "The differential is far from the market for this grade.",
    "PORT": "Port doesn't fit the delivery basis or the grade.",
    "UNKNOWN_GTC": "The general terms named aren't ones the desk recognises.",
    "TOLERANCE_HIGH": "Quantity tolerance is above the normal range.",
    "PRICING_WINDOW": "The pricing period is far from when the cargo loads.",
    # physical deals: evidence and recap checks
    "EVIDENCE_MISSING": "Some terms have no supporting quote from the thread.",
    "EVIDENCE_NOT_FOUND": "A quoted line isn't in the thread; the value may be made up.",
    "RECAP_MISMATCH": "The recap email disagrees with what was agreed in chat; challenge the recap.",
    "RECAP_UNPARSEABLE": "A recap email was sent but couldn't be read.",
    "NO_OUTPUT": "Extraction produced nothing; read the thread manually.",
}


def explain(flag: str) -> str:
    """Return the plain-English meaning of a flag, or the code itself if it is new."""
    return FLAG_TEXT.get(flag, flag)

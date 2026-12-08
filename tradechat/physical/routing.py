"""Who gets booked without a person looking.

one_source: the engine says agreed, no rule fires, evidence checks pass.
two_source: as above, AND a recap exists, AND the recap parsed by code agrees with the
engine's reading of the chat on every term. This is the policy the API uses (auto_book).
"""

from __future__ import annotations

from typing import Any

from .recap_parser import RecapParseError, parse_recap
from .schema import DealStatus, PhysicalExtraction, Thread
from .validate import check_evidence, cross_check, enrich, validate_deal


def assess(thread: Thread, x: PhysicalExtraction | None, has_evidence: bool, engine: str) -> dict[str, Any]:
    """Work out the flags and routing for one engine output.

    Returns flag names (for scoring), the same flags with their details (for the reviewer:
    which terms the recap disagrees on, which quotes weren't found), and whether one-source
    and two-source routing would book it without a person.
    """
    if x is None:
        no_output = [{"flag": "NO_OUTPUT", "detail": "the extractor returned nothing"}]
        return {"flags": ["NO_OUTPUT"], "details": no_output, "auto_one": False, "auto_two": False}
    unreadable: list[dict[str, Any]] = []
    try:
        recap = parse_recap(thread)
    except RecapParseError as e:  # a recap we can't read means no cross-check: a person must look
        recap = None
        unreadable = [{"flag": "RECAP_UNPARSEABLE", "detail": str(e)}]
    flags = validate_deal(x.deal) + unreadable
    ev = check_evidence(x, thread) if has_evidence else []
    xc = cross_check(x.deal, enrich(recap) if recap else None) if engine != "recap" else []
    names = [f["flag"] for f in flags + ev + xc]
    agreed = x.deal.status == DealStatus.AGREED
    auto_one = agreed and not flags and not ev
    auto_two = auto_one and recap is not None and not xc and engine != "recap"
    details = [dict(t) for t in sorted({tuple(f.items()) for f in flags + ev + xc})]
    return {"flags": sorted(set(names)), "details": details, "auto_one": auto_one, "auto_two": auto_two}

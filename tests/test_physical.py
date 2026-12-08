import asyncio
import json
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from eval.run_physical_eval import score
from tradechat.physical import parsing
from tradechat.physical.agent import SYSTEM_PROMPT, PhysicalAgent
from tradechat.physical.generator import generate
from tradechat.physical.recap_parser import parse_recap
from tradechat.physical.routing import assess
from tradechat.physical.schema import DealStatus, Evidence, PhysicalDeal, PhysicalExtraction, Thread
from tradechat.physical.validate import check_evidence, cross_check, enrich, validate_deal

ROOT = Path(__file__).resolve().parent.parent
ROWS = [json.loads(line) for line in open(ROOT / "data" / "physical_test.jsonl")]


def first(scenario):
    r = next(r for r in ROWS if r["scenario"] == scenario)
    return r, Thread.model_validate(r["thread"]), PhysicalDeal.model_validate(r["truth"])


def test_committed_test_set_matches_generator():
    assert ROWS == generate(len(ROWS), 21)


def test_shorthand_parsers():
    assert parsing.parse_quantity("1.2mb") == {"quantity": 1_200_000, "unit": "bbl"}
    assert parsing.parse_quantity("30k mt") == {"quantity": 30_000, "unit": "mt"}
    assert parsing.parse_dates("29 Dec - 2 Jan") == {"start": "2026-12-29", "end": "2027-01-02"}
    assert parsing.parse_pricing_window("5 days post BL (BL excluded)")["quotes_after"] == 5
    assert parsing.parse_differential("+55c") == {"differential": 0.55}


def test_truth_flags_and_cross_check_are_exact():
    xs = [PhysicalExtraction(deal=PhysicalDeal.model_validate(r["truth"])) for r in ROWS]
    th = [Thread.model_validate(r["thread"]) for r in ROWS]
    s = score(ROWS, xs, [assess(t, x, False, "truth") for t, x in zip(th, xs)])
    assert s["flag_precision"] == s["flag_recall"] == 1.0
    assert s["recap_mismatch_recall"] == 1.0 and s["routing"]["two_source"]["wrong_among_auto"] == 0


def test_recap_contradiction_and_late_change_are_caught():
    for scn in ("recap_mismatch", "laycan_moved"):
        r, thread, truth = first(scn)
        recap = enrich(parse_recap(thread))
        flags = cross_check(truth, recap)
        assert flags and all(f in flags[0]["detail"] for f in r["recap_mismatch_fields"])


def test_evidence_check_catches_made_up_quotes():
    r, thread, truth = first("chat_only")
    good = [
        Evidence(field=f, quote=thread.messages[-2].text[:20])
        for f in (
            "side",
            "counterparty_trader",
            "grade",
            "quantity",
            "quantity_unit",
            "tolerance_pct",
            "tolerance_option",
            "incoterm",
            "load_port",
            "discharge_port",
            "laycan_start",
            "laycan_end",
            "price",
            "payment_days",
            "security",
            "gtc",
            "law",
        )
    ]
    assert check_evidence(PhysicalExtraction(deal=truth, evidence=good), thread) == []
    bad = good[:-1] + [Evidence(field="law", quote="governed by Swiss law")]
    assert check_evidence(PhysicalExtraction(deal=truth, evidence=bad), thread)[0]["flag"] == "EVIDENCE_NOT_FOUND"
    assert check_evidence(PhysicalExtraction(deal=truth, evidence=good[:3]), thread)[0]["flag"] == "EVIDENCE_MISSING"


def test_rules():
    from datetime import timedelta

    _, _, d = first("clean_recap")
    names = lambda deal: {f["flag"] for f in validate_deal(deal)}  # noqa: E731
    assert "LAYCAN_ORDER" in names(d.model_copy(update={"laycan_end": d.laycan_start - timedelta(days=1)}))
    assert "TOLERANCE_HIGH" in names(d.model_copy(update={"tolerance_pct": 15.0}))
    p = d.price.model_copy(update={"differential": d.price.differential + 10})
    assert "OFF_MARKET_DIFF" in names(d.model_copy(update={"price": p}))
    assert validate_deal(PhysicalDeal(status=DealStatus.NOT_AGREED)) == []


SEEN = []


class Scripted(BaseChatModel):
    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_msgs:
            msg = AIMessage(content="", tool_calls=[{"name": "parse_dates", "args": {"text": "12-14 Jan"}, "id": "a"}])
        else:
            c = tool_msgs[-1].content
            SEEN.append(json.loads(c if isinstance(c, str) else c[0]["text"]))
            msg = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "PhysicalExtraction",
                        "id": "b",
                        "args": {
                            "deal": {
                                "status": "subject",
                                "side": "buy",
                                "counterparty_trader": "lucia.calder",
                                "counterparty": "WRONG",
                                "laycan_start": SEEN[-1]["start"],
                                "laycan_end": SEEN[-1]["end"],
                            },
                            "evidence": [{"field": "laycan_start", "quote": "12-14 Jan"}],
                        },
                    }
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_physical_agent_loop_through_mcp():
    class ScriptedAgent(PhysicalAgent):
        def build(self, tools):
            return create_agent(Scripted(), tools, system_prompt=SYSTEM_PROMPT, response_format=PhysicalExtraction)

    _, thread, _ = first("clean_recap")
    x, meta = asyncio.run(ScriptedAgent().extract(thread))
    assert meta["tool_calls"] == ["parse_dates", "PhysicalExtraction"]
    assert str(x.deal.laycan_start) == "2027-01-12"
    assert x.deal.counterparty == "CALD"  # model said WRONG; code resolved it from the handle


def test_enrich_canonicalises_benchmark_and_gtc():
    _, _, d = first("clean_recap")
    loose = d.model_copy(update={"gtc": "bp gtcs 2015", "price": d.price.model_copy(update={"benchmark": "DTD"})})
    e = enrich(loose)
    assert e.gtc == "BP 2015 GTCs" and e.price.benchmark == "DATED_BRENT"
    from tradechat.physical.validate import _canon_benchmark

    assert _canon_benchmark("CIF_NWE_ULSD") == "PLATTS_CIF_NWE_ULSD"  # seen in live run 6
    assert _canon_benchmark("CIF_NWE") == "CIF_NWE"  # ambiguous: left as written, gets flagged


def test_rules_can_be_tested_one_at_a_time():
    import datetime as dt

    from tradechat.physical import validate as v

    gold = next(
        PhysicalDeal.model_validate(val)
        for line in open(ROOT / "data" / "physical_dev.jsonl")
        for val in json.loads(line).values()
        if isinstance(val, dict) and val.get("incoterm") == "FOB" and val.get("laycan_start")
    )
    wide = gold.model_copy(update={"laycan_end": gold.laycan_start + dt.timedelta(days=v.MAX_LAYCAN_SPREAD_DAYS + 1)})
    assert [f["flag"] for f in v.check_laycan(wide)] == ["LAYCAN_WIDE"]
    assert v.check_ports(gold.model_copy(update={"load_port": None})) == [
        {"flag": "PORT", "detail": "FOB deal with no load port"}
    ]
    assert v.check_tolerance(gold.model_copy(update={"tolerance_pct": v.MAX_TOLERANCE_PCT + 5}))

# Physical cargo deal capture

Futures trades fit in eight fields. A physical cargo deal is negotiated over hours, across chat, phone and email, and its price is a formula rather than a number. This module captures those deals and decides which ones can be booked without a person checking them.

## How these deals are done

1. **Negotiation.** One side offers a cargo: grade, size, delivery basis and port, laycan. Then the two sides haggle over the differential to a benchmark.
2. **Agreement**, sometimes "subject to" credit approval, vessel acceptance or management sign-off. Until the condition is lifted, there is no firm deal.
3. **Recap.** Usually the seller emails a short list of the agreed terms. Court cases show what a typical recap contains: quantity with a tolerance and whose option it is, quality, delivery basis and port, laycan, a Platts-based price and pricing period, payment days after the bill of lading (BL), security, and governing law ([Vitol v Jeda, 2022](https://caselaw.nationalarchives.gov.uk/ewhc/comm/2022/2494)).
4. **GTCs and long-form contract.** The recap usually brings in one side's general terms and conditions. Disputes often turn on whose terms won, as in BP v Glencore over a contaminated crude cargo ([i-law summary](https://www.i-law.com/ilaw/doc/view.htm?id=435547)).

**Pricing** is a benchmark averaged over a window, plus a differential. The window is often tied to the BL date: "2-1-2" means two quotes before the BL date, the BL day itself and two after. It can also be a fixed set of dates or a calendar-month average. Platts describes market practice for CIF Rotterdam cargoes as pricing off a deemed BL date set relative to the narrowed three-day laycan ([Platts note](https://www.spglobal.com/energy/en/pricing-benchmarks/our-methodology/subscriber-notes/080723-platts-clarifies-deemed-bl-pricing-minimum-volume-freight-fallback-mechanisms-and-quality-performance-for-dated-brent)).

**Controls.** ISDA's guidance for commodities is that both parties capture the trade, every revision is made in the capture system rather than downstream, and broker recaps and counterparty affirmation act as controls ([ISDA](https://www.isda.org/attachment/NDM0Ng==/CommoditiesLifecycleEvents)). Capco reports that physical scheduling and logistics remain among the least standardised processes, with Excel still in common use ([Capco, 2024](https://capco.com/-/media/CapcoMedia/CAPCO/Intelligence-2024/Americas/PDFs/Accelerating-Trading-by-Addressing-Manual-Processes_Capco_2024.ashx)).

## Extraction best practice, and where it shows up here

| Practice | Here |
|---|---|
| Constrain the model's output to a schema, then validate it in code, with a fallback path ([MLflow](https://mlflow.org/articles/structured-outputs-llm/)) | `PhysicalDeal` / `PhysicalExtraction` as structured output, with Pydantic validation and deterministic rules |
| Use plain code wherever it can work, and the model only where it can't ([Microsoft ISE](https://devblogs.microsoft.com/ise/separating-deterministic-extraction-from-ai-inference)) | Recaps are parsed by code (`recap_parser.py`). Dates, units, pricing windows and differentials are converted by code exposed as MCP tools. The model only decides which text is the agreed term. |
| Tell stated values apart from inferred ones | Every field needs a quote from the thread, and code checks each quote really appears there (`check_evidence`) |
| Check results independently before accepting them | The model's reading of the chat and the code's reading of the recap are kept independent (the agent has no recap tool) and compared field by field |
| Send low-confidence cases to a person | `two_source` routing: auto-book only if the deal is agreed, no rules fire, the evidence checks pass, and the chat and recap agree on every term |
| Evaluate field by field, and say when the data is synthetic | `eval/run_physical_eval.py`; all threads are generated, and this document says so |

## The model

`PhysicalDeal` contains:
- status: agreed, subject, or not agreed
- our side and the counterparty
- grade, quantity, unit, tolerance and whose option it is
- delivery basis (FOB, CIF or DES) and port
- laycan
- price: benchmark, window (BL window, fixed dates, or month average), differential and its unit
- payment days after BL, security, GTCs and law

## Test threads and their traps

`data/physical_test.jsonl` holds 120 threads, generated with a fixed seed. The traps:

| Scenario | What makes it hard |
|---|---|
| clean_recap | Haggled differential: only the last accepted one counts |
| chat_only | No recap, so the chat is the only source |
| recap_mismatch | The recap misstates one term (differential, laycan, tolerance option, payment days). The chat terms stand and the mismatch must be flagged. |
| laycan_moved | The laycan is changed in chat after the recap: record the new one, and flag that the recap is stale |
| subject_lifted / subject_failed / subject_open | "Done subject to credit": becomes agreed, falls away, or is still pending |
| not_agreed | The negotiation never closes |
| off_market | The agreed differential is far from the market: book it, but flag it |

The shorthand is varied throughout: 600kb, 1.2mb, 30kt, +55c, 2-1-2, BL+30, "sellers opt", month codes. The small talk includes dates and numbers that have nothing to do with the deal.

## Results

| | Correct deals (sanity check) | Recap parser only (120 threads) | LLM agent, Gemini, live run 7 (39 test threads) | LLM agent, Gemini, live run 8 (36 test threads) | One-call reader, live run 16 (28 test threads) |
|---|---|---|---|---|---|
| Status accuracy | 100% | 73.3% | **100%** | **100%** | **100%** |
| False agreements | 0 | 0 | **0** | **0** | **0** |
| Deal exact match | 100% | 48.3% | 83.3% (25 of 30) | 89.3% (25 of 28) | **95.2%** (20 of 21) |
| Recap mismatches caught | 100% | 0% (it trusts the recap) | **100%** | **100%** | **100%** |
| Auto-booked, one source | 67, 0 wrong | **48, 19 wrong** | 21, 3 wrong | 18, 2 wrong | 13, 1 wrong |
| Auto-booked, two sources agree | 29, 0 wrong | not possible (one source) | 5, **0 wrong** | 5, **0 wrong** | 3, **0 wrong** |

On real model output (gemini-3.5-flash-lite on the held-out test set), the agent got every deal's status right and caught every recap contradiction in both runs.
- **One-source policy:** booking on the chat alone would have auto-booked 18 to 21 deals, 2 or 3 of them wrong.
- **Two-source policy:** it auto-booked 5, none wrong, both times.

Run 7's misses: four FOB deals with a discharge port filled in (there isn't one on FOB), one of them the model writing the word "null" as the port, and one governing law taken from the recap instead of the chat. Since then the schema turns placeholder text ("null", "n/a") into a real blank. Run 8's three misses: two FOB deals with a discharge port again (one also read as CIF), and one grade written as "ULSD10PPM-NWE" instead of the code `ULSD_10PPM`. Both are fixable in code (drop the discharge port on FOB; map grade spellings to codes as benchmarks already are), but those fixes were spotted on the test set, so they'd need checking on fresh threads before the score counts.

Run 16 used the one-call reader: one model call per thread (33 calls for 28 threads, counting re-asks), with the grade, port and benchmark lists in the prompt and quantity, laycan and pricing window re-read in code from the quotes. Its two misses: a price on a deal still subject, and a load port on a deal whose laycan moved. The test samples differ in size between runs (21 to 30 agreed deals), so compare them as a range, not a ranking.

Threads that didn't run (Gemini "503: high demand", or the free daily quota running out) are reported, not scored: 1 in run 7, 4 in run 8.

```bash
python -m eval.run_physical_eval --engine truth
python -m eval.run_physical_eval --engine recap
python -m eval.run_physical_eval --engine agent                     # needs GEMINI_API_KEY (or another provider's key)
```

## Not covered yet

- **Quality specs** (API gravity, sulphur, "as per TOR typicals"), demurrage and laytime, nomination procedures, inspection.
- **Multi-cargo or term deals**, partials, and deals that are then hedged with paper.
- **Phone or voice-broker agreements** that appear in the thread only as "as discussed".
- **Real recaps**, which vary by counterparty template. The parser would need a template per counterparty, with the model as the fallback.

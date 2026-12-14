# Trade chat capture

Commodity traders agree deals in instant-message chats. Someone then has to retype each deal into the booking system, confirm it, check it against the exchange's records, and answer questions about the resulting book. This project automates that chain end to end:

1. **Capture.** A model reads a chat in **one call** and reports what it says, in its own words: who took the price and with which word, the product, month and size as written. Plain code then does every conversion (our side, product code, tenor, lots, counterparty code) and drops any quote that isn't in the chat.
2. **Check.** Deterministic code flags off-market prices, off-tick prices, and unknown or suspended counterparties. The model extracts the trade but doesn't decide what gets flagged.
3. **Book.** Tickets go into Postgres as "inferred" and wait for a person to confirm or reject them. Every change is kept as an event, so the full history of each trade can be shown.
4. **Reconcile.** The book is matched against exchange clearing confirms, and every break is listed.
5. **Review.** Middle office works the queue in a review screen: each trade with its flags in plain English, next to the original conversation with the model's supporting quotes highlighted.
6. **Ask and search.** An agent answers questions like "what's our net Brent position in March?" through read-only tools in the same process (also published over MCP for Claude Desktop), and "which deals fell through on credit?" by searching the stored conversations (retrieval-augmented generation). It never writes SQL.

Each stage has its own eval. All data is synthetic: invented counterparties, invented curves, generated chats. No client or market data is used.

This is the same problem commercial products are now being sold to solve: chat-to-ETRM trade capture with a person reviewing each ticket.

## Example

Our trader is `jfox`. From `examples/chat.json`:

```
[08:30:54] jfox:         2 secs, on the phone
[08:31:43] jfox:         Henry May-27-Jun-27 pls
[08:33:09] s.okafor:     +0.077 bid, +0.080 offered
[08:34:16] jfox:         mine x10
[08:34:38] s.okafor:     deal
[08:35:37] jfox:         cxl that pls, wrong size
[08:36:54] s.okafor:     ok cxl
[08:37:46] jfox:         redo 15 same level?
[08:38:01] s.okafor:     done
```

Correct ticket: **DONE, we buy 15 lots of the Henry Hub MAY27/JUN27 spread at 0.08, counterparty NGET**. To get this right, the extractor has to read "Henry" as Henry Hub and "May-27-Jun-27" as a calendar spread, see that "mine" means we buy at the offer, and work out that the cancel was overridden by a re-do at a new size. The rule-based baseline books 10 lots (the size before the cancel) with no price.

## Physical cargo deals

A second module captures physical cargo deals, which are negotiated across chat and email and priced by formula: benchmark, averaging window around the BL date, and a differential. The design follows current market practice:
- Code parses the recap email.
- The model reads the chat, with a quote as evidence for every value.
- Code converts the dates, units and pricing windows.
- The model's reading of the chat is checked against the recap.
- A deal is booked automatically only when the two sources agree.

Trusting the recap alone would auto-book 48 of 120 test deals, and 19 of those would be wrong. With the one-call reader (live run 16, 28 test threads), 20 of 21 agreed deals were exactly right, with every status right and no false agreements. Full write-up, sources and results: [docs/physical.md](docs/physical.md).

## Architecture

```mermaid
flowchart LR
    C[Chat / webhook] -->|JWT| API[FastAPI on Lambda]
    API -->|job row + 202| DB[(Postgres<br/>trades, physical deals,<br/>events, jobs)]
    API -->|job id| Q[SQS] --> W[Worker Lambda]
    Q -->|3 failures| DLQ[Dead-letter queue] --> AL[Alarm]
    W --> X[Capture: one model call<br/>Pydantic AI, conversions in code]
    W -->|deterministic checks| DB
    P[Middle office] -->|confirm / reject, version-checked| API
    E[Exchange confirms] --> RC[Reconciliation] --- DB
    QA[Question] --> A[Book agent] <-->|in-process, read-only DB| K[Book tools]
    CD[Claude Desktop / MCP clients] <-->|MCP| K
    W -->|conversation + chunks| DOC[(documents,<br/>pgvector embeddings)]
    K -->|hybrid search| DOC
    UI[Review screen<br/>/review] --> API
    W <-->|rate limit, job locks| RD[(Redis)]
    AF[Airflow, nightly] -->|re-index, re-tag,<br/>reconcile, Excel report| DB
```

**What each piece does:**

| Tool | Job here |
|---|---|
| Pydantic AI | Every model call: one typed call per chat or thread, the topic tagger, and the Q&A agent's tool calls |
| MCP | Publishes the read-only book tools to outside clients such as Claude Desktop |
| Postgres + pgvector | The book, the event history, jobs, and the embeddings for search |
| Polars | The book-vs-exchange reconciliation (joins, anti-joins, counts) |
| pandas | The daily Excel report (pivot of positions, trade P&L, breaks, review queue) |
| Redis | One model-call rate limit shared by every worker, and a lock so each job runs on one worker |
| Airflow | The nightly schedule: re-index and re-tag, reconcile, write the report |
| OpenTelemetry | Tracing: one trace per request, across the queue, down to each model call, tool call and SQL statement; viewable in Grafana or Datadog |
| FastAPI, SQS, Lambda (SAM) | The API, the job queue and the workers |

- **The API never waits on a model.** Anything that calls one is recorded as a job, returns `202`, and runs in the worker, because API Gateway stops waiting after 30 seconds. Jobs are idempotent, failures are retried by SQS, and permanent failures alarm from the dead-letter queue.
- **Signed tokens with roles.** Callers authenticate with JWTs (your identity provider's published keys in production) and get roles: `trader`, `middle_office`, `viewer`, `service`. The approver's identity comes from the token, so the segregation-of-duties check means something.
- **Versioned migrations.** The schema changes only through Alembic migrations, and CI fails if the code and the migrations disagree.
- **One validated settings object.** The app refuses to start in production with unsafe settings (no auth, a short secret, SQLite).
- **Reference data comes from validated files**, swappable per environment.
- **JSON logs with request and job IDs.** Every model and tool call is logged with its timing and token counts.

Deploying and operating it: [docs/deploy.md](docs/deploy.md).

### API (v1)

| Route | Who | What |
|---|---|---|
| `POST /v1/jobs/futures-extract` | trader, middle_office, service | Chat → ticket, as a job |
| `POST /v1/jobs/physical-extract` | trader, middle_office, service | Negotiation thread → deal, as a job |
| `POST /v1/jobs/ask` | any | Question about the book, as a job |
| `GET /v1/jobs/{id}` | any | Status, result or error |
| `GET /v1/trades`, `/v1/physical-deals` | any | The book; `?state=inferred` is the review queue |
| `POST /v1/trades/{id}/confirm`, `/reject` (same for physical deals) | middle_office | Must send the `version` reviewed; refused for your own trade |
| `GET /v1/trades/{id}/history` | any | Every event: who, what, when |
| `GET /v1/reconcile` | middle_office | Book vs exchange confirms |
| `GET /v1/trades/{id}` | any | One trade in any state |
| `GET /v1/documents/{id}` | any | The chat or thread as received, and what was booked from it |
| `GET /v1/search?q=` | any | Hybrid search over every stored conversation (`kind`, `counterparty` filters) |
| `GET /v1/topics`, `/v1/topics/{topic}` | any | Desk topics with counts; every conversation with a topic, and how many were checked |
| `GET /v1/flags`, `/v1/me` | any | Flag meanings; the caller's roles (for the review screen) |
| `GET /review/` | public page | The review screen; its data calls need a token |
| `GET /health`, `/ready` | public | Liveness; readiness (DB, migrations at head, model key) |

### Book tools

The Q&A agent calls these in-process; `mcp_server/book_server.py` publishes the same functions over MCP.

| Server | Tool | What it does |
|---|---|---|
| desk-book | `get_positions` | Net lots by product and month, spreads split into legs |
| | `list_trades` | Filter by product, month, counterparty, side, state |
| | `get_mark_to_market` | P&L against today's curve, by currency |
| | `get_curve_shift_pnl` | P&L change for a parallel curve move |
| | `reconcile_with_exchange` | Breaks between book and clearing confirms |
| | `get_trade_history` | Every event on a trade: who and when |
| | `list_counterparties` | Names to codes |
| | `search_documents` | Search the original chats and threads; results link to the trade or deal booked from each |
| | `list_by_topic` | Every negotiation tagged with a topic, with the quote that shows it and how many were checked |
| | `list_physical_deals` | Physical deals by status (agreed, subject, not agreed), with counts |

The book tools are fixed, parameterised queries. The model chooses the tool and the filters, and nothing it does can change a trade.

## Review screen

`/review/` is a single page served by the API (no build step, no third-party scripts, locked down by a strict content security policy). Middle office sees the queue of trades and deals waiting for review. Opening one shows:
- **Needs your attention:** each flag in plain English, with its detail (e.g. which terms the recap disagrees on).
- **What was read:** the extracted terms. Hovering a term highlights the line of the conversation it came from.
- **Original thread:** the conversation exactly as received, with the model's evidence quotes highlighted.
- **Confirm / Reject:** sent with the version on screen. The buttons say why they're disabled (your own trade, not middle office, still subject to a condition), and if someone changed the trade meanwhile the screen reloads it instead of confirming terms nobody saw.

![Physical deal review](docs/img/review-physical.png)

The search box searches every stored conversation and links each hit to the trade or deal booked from it:

![Search](docs/img/review-search.png)

Try it locally with recorded Gemini output (or with the offline extractors if you leave out the result files):

```bash
python scripts/seed_demo.py --db sqlite:///data/demo.db
TRADECHAT_DB_URL=sqlite:///data/demo.db TRADECHAT_AUTH_MODE=none TRADECHAT_EMBED_MODEL=hash uvicorn api.app:app
# open http://localhost:8000/review/
```

## Search over conversations (RAG)

Every chat and thread is stored as it arrived (`tradechat/documents.py`), split into chunks and embedded, so questions about *what was said* can be answered from the source:
- **Chunks:** a futures chat stays whole; a physical thread becomes overlapping windows of chat plus one chunk per email. Each chunk starts with a header (date, traders, counterparty) so it makes sense on its own.
- **Embeddings:** Gemini `gemini-embedding-001` at 768 dimensions, with separate document and query task types. Stored in Postgres with **pgvector** and an HNSW index, in the same database as the book, so there's nothing extra to run or pay for.
- **Hybrid retrieval:** meaning (vector distance) and exact words (BM25 over the Postgres full-text index) are merged with reciprocal rank fusion. Exact words matter in this domain: grade names, ports and codes like "2-1-2" are where meaning-only search is weakest.
- **Linked to the book:** each result carries the trade or deal booked from that conversation and its state, so the agent can combine "what was said" with "what we hold".
- **Grounded answers:** the book agent cites the document ids it used; if search returns nothing relevant it says so.

### Complete lists: topics tagged on arrival

Search ranks and returns the best few matches, so "list every deal held up by credit approval" gets examples, not all of them (in live run 10 the agent cited 2 of the 9 conversations about freight). For questions the desk asks again and again, each physical thread is instead **read once when it arrives** and tagged with a fixed set of topics (`tradechat/tagging.py`): credit approval, vessel approval, laycan changed after agreement, no deal, port congestion, freight, demurrage.
- Each tag must come with a quote; a tag whose quote isn't in the thread is dropped, so the model can't invent one.
- Every checked thread is recorded, tagged or not, so a list can say "checked 120 of 120". If some threads haven't been tagged yet (the model was down), the list says it may be incomplete.
- "List every…" then becomes a lookup: the `list_by_topic` tool, `GET /v1/topics/{topic}`, and the "List every…" menu on the review screen.
- New topics mean re-tagging past threads (`python -m tradechat.tagging tag`), so the list is kept short and desk-specific.

## The book

`trades` holds the current state of each trade. `trade_events` is append-only. Both are written in the same transaction.

```
inferred --confirm--> confirmed          any --cancel--> cancelled
inferred --reject---> rejected           confirmed --amend--> inferred (needs confirming again)
```

Reading a chat again after it has moved on (a late amendment, say) creates an AMENDED event and sends the trade back for confirmation. It doesn't silently change a confirmed trade.

### Controls

| Control | How it's enforced |
|---|---|
| Nobody approves terms they didn't see | Optimistic locking. Every write is `UPDATE … WHERE version = <version read>`, and a confirm must name the version the person reviewed. If the ticket changed in between, the confirm is refused (HTTP 409). |
| The trader can't approve their own trade | The chat's trader is stored on the trade; their confirm or reject is refused (HTTP 403). |
| The question agent can't change the book | Its MCP server opens read-only database sessions (Postgres `READ ONLY` transactions, SQLite `query_only`), so the database itself refuses writes. |
| Every change can be traced to a person or model | Each event records the actor, including the model name for agent captures (`agent:<model>`). |
| Ticket rules | The Pydantic schema checks tenor format, positive volume, and spread structure matching the tenor. Database constraints check valid states and positive volume a second time. |

### Reconciliation and the daily report

**Reconciliation** (`book.reconcile`, Polars) matches the book against the exchange's clearing confirms in three passes:
- exact matches as a join on side, product, month, lots and price, with trades on identical terms each paired to a different confirm;
- near misses: the remaining trades paired with the closest confirm on the same product and month, reported as breaks with the fields that differ;
- what's left on either side: anti-joins, reported as "in the book, not at the exchange" and the reverse.

It was moved from plain Python loops to Polars and checked against the old version: identical output on the test book, and the same on 3,000 random books apart from equally valid choices between confirms that are equal to 6 decimal places.

**The daily report** (`tradechat/reports.py`, pandas, `GET /v1/reports/daily.xlsx` for middle office) is one workbook:
- **Summary:** trades by state, P&L by currency, breaks, physical deals by status.
- **Positions:** net lots as a product × month grid.
- **Trade P&L:** every live trade marked to today's curve. The pandas calculation is checked against the book's own figure to the cent.
- **Breaks:** everything reconciliation couldn't match.
- **Review queue:** everything waiting for review, with flags in plain English.

### Several workers, one budget (Redis)

In AWS many worker Lambdas run at once.
- **Shared rate limit.** Each worker used to count its own model calls, so ten of them could together send ten times the provider's limit. With `TRADECHAT_REDIS_URL` set, every model call takes a token from one bucket in Redis. A Lua script takes the token in one atomic step on Redis's own clock, so workers on different machines agree.
- **One worker per job.** SQS can deliver a job twice. A Redis lock (`SET NX` with an expiry) makes the second worker skip it. If a worker crashes, its lock expires and the job is retried. A worker can only release a lock it still holds.
- **Without Redis**, it falls back to an in-process limiter and no lock, which is fine for one process.

### Tracing (OpenTelemetry)

Set `OTEL_EXPORTER_OTLP_ENDPOINT` and every request becomes one trace, a tree of timed steps:

```
POST /v1/jobs/physical-extract                      API
  job physical_extract                              worker (joins the same trace across SQS)
    invoke_agent PhysicalReader                     Pydantic AI's span: tokens in and out
      chat gemini-3.5-flash-lite                    the one model call
    document.embed / tag_documents (Pydantic AI)
    SELECT / INSERT ...                             every SQL statement
```

- Model and tool spans use OpenTelemetry's `gen_ai` names (model, input/output tokens, tool name), which Grafana and Datadog both recognise. Search, embedding, tagging and reconciliation spans carry what they did (mode, results, matches, breaks).
- The trace context travels in the SQS message, so the API call and the work it caused are one trace.
- Every JSON log line inside a span carries `trace_id`, and every response carries an `x-trace-id` header: from a log line or a user's complaint to the full trace in one step.
- Because it's OpenTelemetry, the destination is configuration: Grafana Tempo, Datadog, Honeycomb or AWS X-Ray.
- **CI sends a real request and its job to Grafana Tempo and reads the trace back** (`scripts/check_tempo.py`). Locally: `docker compose --profile tracing up`, then Grafana at `localhost:3000`.

### Nightly jobs (Airflow)

`orchestration/dags/tradechat_nightly.py` runs on weekdays at 18:30 London:

```
search index  ─┐
               ├─> reconcile with exchange ─> daily Excel report
topic tags    ─┘
```

- Re-indexing and re-tagging catch anything that failed during the day (an embedding or tagging call hit a quota), so search and "list every…" are complete again by morning.
- Tasks retry with backoff. Missed nights aren't backfilled, and only one run goes at a time.
- The work itself is in `tradechat/nightly.py`, tested with the rest of the code and runnable by hand (`python -m tradechat.nightly`).
- CI loads the DAG in Airflow 3.4 and runs it end to end on a seeded database (`orchestration/tests`). Airflow has its own environment (`requirements-airflow.txt`), because it pins its own versions of shared libraries.

## Test set

`data/test_set.jsonl`: 150 chats generated with a fixed seed (`python -m tradechat.generator --n 150 --seed 7`). A test checks that the file matches the generator exactly, so the labels can't have been edited by hand. `data/dev_set.jsonl` (seed 101) is for prompt work, so the test set stays unseen.

| Scenario | What makes it hard |
|---|---|
| straight | Shorthand prices, month codes, unit conversion, who said "mine" |
| negotiated | Several prices in the chat; only the last agreed one counts |
| amend_volume / amend_price | Agreed amendment replaces the original terms |
| amend_refused | Requested change refused; original terms stand |
| cancelled | Agreed then cancelled: nothing to book |
| cancel_redo | Cancelled then re-done at a new size: book the re-do |
| cancel_refused | Cancel requested and refused: trade stands |
| discussed | No deal, including "done if…", "price is gone" and "done" in small talk |
| fat_finger | Agreed price far from the curve: book it as agreed, flag OFF_MARKET |
| off_tick | Agreed half a tick: flag OFF_TICK |

About 7% of chats use a handle that isn't in the trader directory, and 6% use a suspended counterparty.

## Results

### 1. Capture

The live agent column is **gemini-3.5-flash-lite** on Gemini's free tier, run in CI on the first 60 chats of the held-out test set (live run 6). The prompt and tools were tuned on the separate dev set only.

| | Rule-based baseline (150 chats) | Tool-loop agent, Gemini (60 chats; before the one-call reader) |
|---|---|---|
| Status accuracy | 92.7% | **98.3%** |
| False bookings (booked a trade that didn't happen) | 7 of 34 chats with no standing trade | **0 of 10** |
| Missed trades | 4 of 116 | **0 of 50** |
| Ticket exact match (every field right) | 33.6% | **90.0%** |
| Price / volume / side accuracy | 47.3% / 63.4% / 90.2% | **100% / 98.0% / 92.0%** |
| Flag precision / recall | 40.0% / 85.0% | **100% / 100%** |
| Cost and speed | none | 2.6 model calls and ~7,000 tokens per chat; ~40s each at 12 requests/min |

**One model call per chat (December 2026).** The capture step was rebuilt so the model reads each chat once and code does the conversions (see Design choices). Same 60 test chats, same model:

| | Tool-loop agent (run 6) | One-call reader (run 16) |
|---|---|---|
| Ticket exact match | 90.0% (45 of 50 trades) | **98.0%** (49 of 50) |
| False bookings / missed trades | 0 / 0 | **0 / 0** |
| Side / price / volume | 92% / 100% / 98% | **100% / 98% / 100%** |
| Model calls per chat | 2.6 | **1** |
| Seconds per chat | ~40 | ~13, mostly waiting on the 12 requests/min limit (one call takes 1–2s) |

The first one-call run (run 14) scored 86%: five misses were the model taking the wrong side of a two-way quote. Since then the model reports bid and offer, and code picks the side from the taking word. 49 of 50 is consistent with a true rate of about 90–100%. The two misses left: one chat read as cancelled that was only discussed, and one spread price a tick out.

The baseline gets product, tenor and counterparty right every time. It fails on anything that depends on the order of events in the chat: amendments, re-dos, refused changes and negotiated prices. Side, product, tenor, lots, counterparty and the side of the quote are now worked out in code from the words the model quotes.

**How the live numbers moved, run by run:**
- **Run 3:** nothing completed. gemini-3.8-flash took 49–110s per call on the free tier.
- **Run 4:** 2 items per suite failed to run, both hitting the step limit.
- **Run 5:** nothing failed to run, but the model mis-read side and product.
- **Run 6:** the tool-loop numbers above.
- **Runs 14–16:** the one-call reader (run 15 ran out of daily quota at chat 43 and was completed by run 16).

All runs are in the `eval-results` branch, with each item's prediction, flags and tool-call trace.

### 2. Book and reconciliation

The exchange confirms have 25 breaks injected deliberately: one-tick price differences, size differences, missing confirms, and trades the exchange has that no chat explains.

| | Book from correct tickets | Book from baseline |
|---|---|---|
| Injected breaks found | 25 / 25, nothing else | 22 / 25 |
| Wrong tickets in book | 0 | 84 |
| ...that passed every check and were auto-confirmed | 0 | **16** |
| ...that reconciliation flagged | 0 | 83 |

The checks alone aren't enough: 16 wrong tickets looked clean and were confirmed. Reconciliation is the second line of defence, and it caught all but one. It can't catch a wrong counterparty, because the exchange confirm doesn't carry one.

### 3. Questions about the book (50 questions)

Questions cover positions by month and product, confirmed-only positions, trades and volumes by counterparty (named in full, so the agent has to look up the code), the review queue, mark-to-market, curve-shift P&L and largest trade. Every answer is computed in raw SQL in `eval/book_questions.py`, separately from the Python behind the tools.

| | Answers matching the SQL |
|---|---|
| Book tools called directly | 50 / 50 (SQLite and Postgres) |
| Agent, plain-English questions (Gemini, live run 7, LangChain version) | **30 / 30** |
| Same, with document search and physical deal tools added (live run 10) | **30 / 30** |

#### 4. Search over conversations

`eval/run_retrieval_eval.py` asks plain-English questions about the 120 held-out threads, where the right answers come from how each thread was generated or what it actually says, never from the search being tested. Three of the eight topic questions share no words with their answers ("travelling to Switzerland" → "Geneva"). Each question runs with words only, meaning only, and hybrid.

| Gemini `gemini-embedding-001` (live run 8) | words only | meaning only | **hybrid** |
|---|---|---|---|
| Topic questions: precision@5 | 42% | 62% | **60%** |
| Topic questions: recall@10 | 34% | 48% | **49%** |
| ...no shared words ("Switzerland" → "Geneva"): precision@5 | 0% | 47% | **47%** |
| Cargo lookups ("the Ekofisk cargo with Halyard loading in February"): hit@5 | 97% | 100% | **100%** |
| Cargo lookups: MRR (1 = always first) | 83% | 73% | **93%** |

- **Meaning search is what makes this work:** keyword search finds nothing at all for questions that share no words with the answer.
- **Hybrid is the right default:** as good as meaning-only on topics, and far better at ranking the exact cargo first (MRR 93% vs 73%), because grade names and counterparties are exact words.
- **Where it's weak:** "which negotiations are still waiting on credit sign-off?" (20%). Threads where the subject was lifted read almost the same as ones where it's still open. That's a question about a deal's *state*, which the book answers exactly (`deal_status = subject`), so the agent should use the book for it, not search.
- The offline word-hashing embedder used in tests scores 27% on the no-shared-words questions: a floor, not a result. Scores are identical on SQLite and on Postgres + pgvector.

**The book agent end to end** (live run 10): asked the eight topic questions, it picked its own tools (search for what was said, `list_physical_deals` for where a deal stands), answered all 8, and cited 29 conversations, **all 29 right**. "Which negotiations are still waiting on credit sign-off?" now comes from the book and returns all 10. Its citations are precise rather than exhaustive: for "who mentioned travelling to Switzerland?" it cited 2 of the 9 right threads.

Getting there took one fix round. Run 9 scored 27/30 on book questions and 7/8 here: the model counted rows by hand in a longer trade list and got 38 instead of 37, and with no tool for a deal's status it searched until it hit its step limit. The tools now return counts per state, there is a physical deals tool, and search is capped at three calls per question.

### 5. Complete lists (topic tagging)

`eval/run_tagging_eval.py` tags all 120 held-out threads and scores each topic against the right answer for every thread. Recall is the completeness measure: a list is complete when recall is 100%.

| Topic | right | Keywords (yardstick): precision / recall | **Gemini tagger, live run 11**: precision / recall |
|---|---|---|---|
| credit approval (conditional on, granted or refused) | 28 | 61% / 100% | **100% / 100%** |
| vessel approval | 6 | 100% / 100% | **100% / 100%** |
| laycan changed after agreement | 6 | 5% / 100% | 67% / **100%** |
| no deal | 23 | 100% / 70% | 100% / 83% |
| port congestion | 14 | 100% / 100% | **100% / 100%** |
| freight | 9 | 100% / 100% | 100% / 89% |
| demurrage (never comes up) | 0 | nothing tagged | nothing tagged |
| **Overall** | | 37% / 92% | **96% / 94%** |

Gemini checked all 120 threads with no failures, and every tag's quote was found in its thread (none dropped).

The tagger has since moved from LangChain to Pydantic AI (live run 12, same model, first 30 threads, as the free quota allowed): precision 92% and recall 96%, against 91% and 91% for the LangChain version on the same 30 threads. No failures, and no quotes dropped.
- **Word lists vs the model:** the keyword tagger finds nearly everything but tags far too much ("laycan" is in every thread; "open credit" is a payment term, not a credit approval). The model keeps the recall and fixes the precision.
- **Misses:** "no deal" missed 4 threads that end on "let me come back to you" (arguably not over yet, so a definition question as much as a model error); freight missed one passing "did you see the freight numbers". On 3 threads where the recap email quoted different loading dates from the chat, the model read the recap's dates as an agreed change; that is a recap error, which the deal checks already flag.
- **Answer key fixed after the run:** the first scoring only counted "subject to credit approval" and marked 4 correct tags on refusals ("credit didn't approve") as wrong. The key now matches the topic definitions, and the same recorded tags were re-scored (`--rescore`); nothing was re-run or re-tagged.

| Agent: "list every…" (live run 11) | right | cited | of them right | Run 10, search only |
|---|---|---|---|---|
| ...conversation that touched on shipping costs | 9 | 8 | 8 | 2 of 9 |
| ...negotiation where someone warned about berth congestion | 14 | 14 | **14** | 5 of 14 |
| ...deal made conditional on credit approval | 25 | 22 | 22 | — |
| ...negotiation where loading dates changed after agreeing | 6 | 9 | 6 | — |

The agent used `list_by_topic` for every question and stated coverage ("checked 120 of 120"). Recall went from 2 of 9 and 5 of 14 with search to 8 of 9 and 14 of 14. One lesson: for the credit question the tool returned all 28 tagged threads, but the model copied only 22 of them into its answer. A long list shouldn't go through a model's retelling: the API (`/v1/topics/{topic}`) and the review screen show the tool's list as is.

### 6. Outside benchmark: CompatibL TradeEntry (2024)

CompatibL's QuantMinds hackathon asked for interest rate swap trade entry from trader text: 17 fields per trade, scored over 10 runs each. Only the 12 public preview trades and their answer key are published (`data/compatibl/`, Apache 2.0); the 10 trades the hackathon scored on never were. Both solutions below run on the same model and are scored with a port of CompatibL's scoring rules (`eval/compatibl/`).

| Live run 16, gemini-3.5-flash-lite | Fields right (95% interval) | Failed calls |
|---|---|---|
| CompatibL's own one-step prompt | 91.3% (85.7–95.6) | 0 |
| Ours: the model quotes, code checks and converts | **97.1%** (94.3–99.2) | 1 (scored as zero) |

Two cautions. Our prompt's rules were written after reading the whole public answer key, so this is not a clean held-out test. And one key entry looks wrong: trade 6, "Sell SOFR swap at 3.5%", has us paying fixed, but by market convention (and the key's own trade 1) selling a swap means receiving fixed. We follow convention and lose that trade's points; with it read by convention the score is 97.5%. Our remaining misses are mostly a currency put on a leg from a "$" sign, and a currency code put in the index field.

### Live runs against Gemini (free tier)

Live evals run on GitHub Actions, not on a laptop, so the API key stays in a repo secret:

1. Add a `GEMINI_API_KEY` repository secret (Google AI Studio → Get API key).
2. Edit `eval/ci_config.json`: dataset, how many items, requests per minute. Push it.
3. The `agent-eval` job picks the newest stable Gemini Flash model the key can use (`scripts/pick_gemini_model.py`), runs a one-chat smoke test, then the three agent evals. It publishes the results to the `eval-results` branch (`latest/` plus one folder per run).

Only changes to `ci_config.json` (or a manual run) trigger live evals, so ordinary pushes don't use up the free daily quota. Rate limits, retries, timeouts and a step cap are set by `TRADECHAT_RPM`, `TRADECHAT_MAX_RETRIES`, `TRADECHAT_TIMEOUT` and `TRADECHAT_MAX_STEPS`. If the daily quota runs out mid-run, the rest of the batch is skipped and reported, not scored as wrong.

### Filling in the agent columns locally

```bash
export GOOGLE_API_KEY=...            # or ANTHROPIC_API_KEY / OPENAI_API_KEY with --model
python -m eval.run_eval --engine agent
python -m tradechat.pipeline --engine agent
python -m eval.book_questions --engine agent
```

Any Pydantic AI model name works: `--model openai:gpt-5.1`.

## Running it

```bash
pip install -r requirements-dev.lock
pytest -q                          # 101 tests, 6 of which need Postgres + pgvector (TRADECHAT_TEST_PG) and Redis (TRADECHAT_TEST_REDIS); no API key needed
ruff check . && mypy               # lint and type check, as CI does
```

CI enforces, on every push:
- **PEP 8 style** and import order (ruff), plus bug-prone patterns (flake8-bugbear).
- **PEP 257 docstrings** on every public module, class and function.
- **`mypy --strict`** on all runtime code (API, agents, store, MCP servers).
- **Complexity** at most 12 branches per function. Deal validation is one small function per rule.
- **No unnamed thresholds** in runtime code, no module-level `global`, no `assert` outside tests.

```bash

# Local stack: Postgres + Redis + migrations + API
export TRADECHAT_JWT_SECRET=$(python -c "import secrets;print(secrets.token_hex(32))")
docker compose up --build
TOKEN=$(python scripts/mint_token.py --sub you --roles trader middle_office)
curl -X POST localhost:8000/v1/jobs/futures-extract -H "Authorization: Bearer $TOKEN" \
  -H "content-type: application/json" -d "{\"chat\": $(cat examples/chat.json), \"engine\": \"baseline\"}"
```

The tests run the real Alembic migration, sign real tokens, process jobs through the in-process queue, and start the MCP server over stdio. The reader and agent tests use Pydantic AI's test models in place of the LLM. Live model quality is measured by the evals, which run in CI against Gemini.

## Deploying to AWS

`infra/template.yaml` (SAM) sets up:
- the API function, the worker function and the migration function, all from one image
- the jobs queue and its dead-letter queue
- alarms for the dead-letter queue, the queue backlog and API errors
- API throttling and 30-day log retention
- an optional VPC for the database

Runbook: [docs/deploy.md](docs/deploy.md). Redis and Airflow are optional in AWS; see the runbook for the managed options and what they cost.

## Design choices

- **The model extracts; code checks and enriches; a person confirms.** Flags are recomputed from the final ticket by `tradechat/validate.py`, and the counterparty code is resolved in code from the chat handle rather than taken from the model. Nothing reaches "confirmed" without a person, or a rule a person set.
- **False bookings are reported separately.** A missed trade turns up at reconciliation. A trade booked that never happened creates a position, a confirmation and a settlement that all have to be unwound.
- **Book what was agreed, flag what looks wrong.** The extractor never corrects a fat-fingered price.
- **History, not overwrites.** Amendments and cancellations are events, so the book can always say what it looked like at any point and who changed it.
- **No model-written SQL.** The question agent only has fixed, read-only tools. That's less flexible than text-to-SQL, but it can't run a bad query against the book, and each tool can be tested against independent SQL.
- **One model call per extraction.** The model quotes; code converts. An earlier version ran a tool loop over two MCP servers: several model calls and about 40 seconds per futures chat, plus a server process per batch. The reference lists now sit in the prompt and the conversions run in code, so each chat or thread is one request. MCP stays where it pays: publishing the read-only book tools to outside clients.
- **Lambda-safe database connections.** No connection pool inside Lambda, because frozen containers leave stale connections; RDS Proxy does the pooling.

## Limits and next steps

- No live chat connectors (Bloomberg IB, ICE Chat, Symphony). Chats arrive through the API; a connector would be a small service that posts to it as the `service` role.
- MCP runs over stdio inside the Lambda container. At higher volume the MCP servers would run as their own services over streamable HTTP (all three already support `--transport streamable-http`).
- Jobs and trades are visible to every authenticated user. Several desks sharing one deployment would need per-desk scoping.
- One trade per chat. Real chats often hold several trades, part-fills and give-ups.
- Exchange spreads are matched as one line; real clearing reports split them into legs.
- Curves are static, and there's one trade date.
- Real chat is messier still: typos, mixed languages, voice-broker recordings.
- Search covers the conversations, not yet contract documents (GT&Cs, product definitions). Those would go in the same `documents` table with their own chunker.
- The review screen takes a pasted token. In production it would sign in through the identity provider (OIDC with PKCE).
- Keyword ranking is BM25 in Python over Postgres full-text matches: right at desk scale, but at millions of chunks a BM25 index (pg_search, OpenSearch) would replace it.
- Next: multi-trade chats, and an ETRM sandbox as the booking target.

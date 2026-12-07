# Trade chat capture

Commodity traders agree deals in instant-message chats. Someone then has to retype each deal into the booking system, confirm it, check it against the exchange's records, and answer questions about the resulting book. This project automates that chain end to end:

1. **Capture.** An LLM agent (LangChain) reads a chat and returns a trade ticket. An MCP server gives it desk reference data: counterparties, contract specs, forward curves and tenor shorthand.
2. **Check.** Deterministic code flags off-market prices, off-tick prices, and unknown or suspended counterparties. The model extracts the trade but doesn't decide what gets flagged.
3. **Book.** Tickets go into Postgres as "inferred" and wait for a person to confirm or reject them. Every change is kept as an event, so the full history of each trade can be shown.
4. **Reconcile.** The book is matched against exchange clearing confirms, and every break is listed.
5. **Ask.** A second agent answers questions like "what's our net Brent position in March?" through read-only MCP tools. It never writes SQL.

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

Trusting the recap alone would auto-book 48 of 120 test deals, and 19 of those would be wrong. Full write-up, sources and results: [docs/physical.md](docs/physical.md).

## Architecture

```mermaid
flowchart LR
    C[Trader chat] --> X[Capture agent]
    X <-->|MCP| R[desk-refdata server<br/>counterparties, specs, curves]
    X --> V[Deterministic checks]
    V --> B[(Postgres<br/>trades + trade_events)]
    P[Trader] -->|confirm / reject| B
    E[Exchange clearing confirms] --> RC[Reconciliation]
    B --> RC
    Q[Question] --> A[Book agent]
    A <-->|MCP, read-only| K[desk-book server<br/>positions, trades, MTM, breaks]
    K --> B
```

Everything is exposed through a FastAPI app (`/extract`, `/extract/physical`, `/trades`, `/trades/{id}/confirm`, `/trades/{id}/reject`, `/trades/{id}/history`, `/reconcile`, `/ask`). It runs on AWS Lambda from a container image.

### MCP tools

| Server | Tool | What it does |
|---|---|---|
| desk-refdata | `lookup_counterparty` | Chat handle → counterparty code, legal name, credit status |
| | `get_contract_spec` | Lot size, units, tick; conversions (5kt gasoil = 50 lots) |
| | `get_forward_curve` | Curve point or spread (first leg minus second leg) |
| | `normalise_tenor` | `H7`, `Mar`, `mar27/apr27` → `MAR27`, `MAR27/APR27` |
| | `check_ticket` | Runs the desk's checks on a draft ticket |
| desk-book | `get_positions` | Net lots by product and month, spreads split into legs |
| | `list_trades` | Filter by product, month, counterparty, side, state |
| | `get_mark_to_market` | P&L against today's curve, by currency |
| | `get_curve_shift_pnl` | P&L change for a parallel curve move |
| | `reconcile_with_exchange` | Breaks between book and clearing confirms |
| | `get_trade_history` | Every event on a trade: who and when |
| | `list_counterparties` | Names to codes |

The book tools are fixed, parameterised queries. The model chooses the tool and the filters, and nothing it does can change a trade.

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

### 1. Capture (150 chats)

| | Rule-based baseline | LangChain agent |
|---|---|---|
| Status accuracy | 92.7% | *run it* |
| False bookings | 7 of 34 chats with no standing trade | *run it* |
| Missed trades | 4 of 116 | *run it* |
| Ticket exact match (every field right) | 33.6% | *run it* |
| Price accuracy | 47.3% | *run it* |
| Volume accuracy | 63.4% | *run it* |
| Flag precision / recall | 40.0% / 85.0% | *run it* |

The baseline gets product, tenor and counterparty right every time. It fails on anything that depends on the order of events in the chat: amendments, re-dos, refused changes and negotiated prices.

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
| LangChain agent, plain-English questions | *run it* |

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

Any LangChain provider works: `--model openai:gpt-5.1`.

## Running it

```bash
pip install -r requirements-dev.txt
pytest -q                                      # 32 tests (37 with Postgres), no API key needed
docker compose up                              # Postgres + API on :8000 (/docs for the UI)
python -m tradechat.pipeline --engine baseline # chats -> book -> reconciliation
python -m eval.book_questions --engine tools
python -m tradechat.ask "How many trades are waiting for confirmation?"
```

Set `TRADECHAT_DB_URL=postgresql+psycopg://...` to use Postgres; the default is a local SQLite file. Store and book tests run on SQLite, and on Postgres too when `TRADECHAT_TEST_PG` is set (CI does this). The agent tests start the real MCP servers over stdio and run the full LangChain graph, with a scripted model standing in for the LLM. That checks the wiring without an API key. Quality is only measured by the evals.

**Use the MCP servers from Claude Desktop** (`claude_desktop_config.json`):

```json
{"mcpServers": {
  "desk-refdata": {"command": "python", "args": ["-m", "mcp_server.server"], "cwd": "/path/to/trade-chat-capture"},
  "desk-book": {"command": "python", "args": ["-m", "mcp_server.book_server"], "cwd": "/path/to/trade-chat-capture",
                "env": {"TRADECHAT_DB_URL": "postgresql+psycopg://..."}}
}}
```

## Deploying to AWS

```bash
aws secretsmanager create-secret --name tradechat/model-keys --secret-string \
  '{"ANTHROPIC_API_KEY":"...","API_TOKEN":"<long random string>","TRADECHAT_DB_URL":"postgresql+psycopg://..."}'
sam build -t infra/template.yaml
sam deploy --guided
curl -X POST "$API_URL/extract?store=true" -H "x-api-token: <token>" \
  -H "content-type: application/json" -d @examples/chat.json
```

The database is any Postgres the function can reach (RDS or Aurora Serverless). The API refuses requests without the `x-api-token` header whenever `API_TOKEN` is set. Every agent call costs model tokens, so don't skip this.

## Design choices

- **The model extracts; code checks and enriches; a person confirms.** Flags are recomputed from the final ticket by `tradechat/validate.py`, and the counterparty code is resolved in code from the chat handle rather than taken from the model. Nothing reaches "confirmed" without a person, or a rule a person set.
- **False bookings are reported separately.** A missed trade turns up at reconciliation. A trade booked that never happened creates a position, a confirmation and a settlement that all have to be unwound.
- **Book what was agreed, flag what looks wrong.** The extractor never corrects a fat-fingered price.
- **History, not overwrites.** Amendments and cancellations are events, so the book can always say what it looked like at any point and who changed it.
- **No model-written SQL.** The question agent only has fixed, read-only tools. That's less flexible than text-to-SQL, but it can't run a bad query against the book, and each tool can be tested against independent SQL.
- **MCP rather than in-process tools, with one session per run.** Reference data and the book are separate services that the agents, Claude Desktop or any future tool can use. The LangChain adapter's default starts a new server process for every tool call (measured at about 0.6s each). Both agents keep one session open for a whole batch instead (about 2ms per call), and the API opens one per request.
- **Lambda-safe database connections.** No connection pool inside Lambda, because frozen containers leave stale connections; RDS Proxy does the pooling.

## Limits and next steps

- The API takes the approving user from the request body. In production it would come from the SSO token, and the segregation check would use that identity.
- MCP runs over stdio inside the Lambda container. At higher volume the two MCP servers would run as their own services over streamable HTTP (both already support `--transport streamable-http`).
- One trade per chat. Real chats often hold several trades, part-fills and give-ups.
- Exchange spreads are matched as one line; real clearing reports split them into legs.
- Curves are static, and there's one trade date.
- Real chat is messier still: typos, mixed languages, voice-broker recordings.
- Next: retrieval over contract terms (GT&Cs, product definitions), multi-trade chats, and an ETRM sandbox as the booking target.

# Trade chat capture

Commodity traders agree deals in instant-message chats. Someone then has to read the chat and book the trade. This project reads a chat and returns the trade ticket that should be booked, plus flags for anything a human should check first.

- An **LLM agent** (LangChain) reads the chat and extracts the ticket.
- An **MCP server** gives the agent desk reference data: counterparty lookup, contract specs, forward curves, tenor shorthand, and a ticket check. Claude Desktop or any other MCP client can use the same server.
- **Deterministic code** decides the flags (off-market price, off-tick, unknown or suspended counterparty). The model extracts the trade but doesn't decide whether it's safe to book.
- An **eval harness** scores extraction against 150 labelled chats, and reports false bookings separately because they're the most expensive mistake.
- Runs as an **HTTP API on AWS Lambda** (container image, SAM template).

All data is synthetic: invented counterparties, invented curves, generated chats. No client or market data is used.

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

## Architecture

```mermaid
flowchart LR
    C[Trader chat] --> API[FastAPI on Lambda]
    API --> A[LangChain agent]
    A <-->|MCP over stdio| M[MCP server: desk-refdata]
    M --> R[(Curves, contract specs,<br/>trader directory)]
    A -->|TradeTicket, structured output| V[Deterministic validator]
    V --> O[Ticket + flags + needs_review]
```

| MCP tool | What it does |
|---|---|
| `lookup_counterparty` | Chat handle → counterparty code, legal name, credit status |
| `get_contract_spec` | Lot size, units, tick size; volume conversions (5kt gasoil = 50 lots) |
| `get_forward_curve` | Curve point or spread (first leg minus second leg) as of trade date |
| `normalise_tenor` | `H7`, `Mar`, `mar27/apr27` → `MAR27`, `MAR27/APR27` |
| `check_ticket` | Runs the desk's checks on a draft ticket |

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

| | Rule-based baseline | LangChain agent |
|---|---|---|
| Status accuracy | 92.7% | *run it* |
| False bookings | 7 of 34 chats with no standing trade | *run it* |
| Missed trades | 4 of 116 | *run it* |
| Ticket exact match (every field right) | 33.6% | *run it* |
| Price accuracy | 47.3% | *run it* |
| Volume accuracy | 63.4% | *run it* |
| Flag precision / recall | 40.0% / 85.0% | *run it* |

The baseline (`tradechat/baseline.py`) is regexes and keyword rules. It gets product, tenor and counterparty right every time. It fails on anything that depends on the order of events in the chat: amendments, re-dos, refused changes, and negotiated prices. Full breakdowns, including every failed chat with the reason, are in `results/`.

To fill in the agent column:

```bash
export ANTHROPIC_API_KEY=...
python -m eval.run_eval --engine agent                        # default model
python -m eval.run_eval --engine agent --model openai:gpt-5.1 # or any LangChain provider:model
```

## Running it

```bash
pip install -r requirements-dev.txt
pytest -q                                   # 11 tests, no API key needed
python -m eval.run_eval --engine baseline
uvicorn api.app:app --reload                # POST /extract with examples/chat.json
python -m mcp_server.server                 # MCP server on stdio
```

The tests start the real MCP server over stdio and run the full agent graph, using a scripted model in place of the LLM. That checks the tool calls and structured output without an API key. Extraction quality is only measured by the eval.

**Use the MCP server from Claude Desktop** (`claude_desktop_config.json`):

```json
{"mcpServers": {"desk-refdata": {"command": "python", "args": ["-m", "mcp_server.server"], "cwd": "/path/to/trade-chat-capture"}}}
```

## Deploying to AWS

```bash
aws secretsmanager create-secret --name tradechat/model-keys \
  --secret-string '{"ANTHROPIC_API_KEY":"...","API_TOKEN":"<long random string>"}'
sam build -t infra/template.yaml
sam deploy --guided
curl -X POST "$API_URL/extract" -H "x-api-token: <token>" \
  -H "content-type: application/json" -d @examples/chat.json
```

The API refuses requests without the `x-api-token` header whenever `API_TOKEN` is set. Every agent call costs model tokens, so don't skip this.

## Design choices

- **The model extracts; code checks.** Flags come from `tradechat/validate.py` and are recomputed from the final ticket. The model's own judgement isn't used for them. Desk controls work the same way: whoever books the trade isn't the one who approves the limit check.
- **False bookings are reported separately.** A missed trade turns up at reconciliation. A trade booked that never happened creates a position, a confirmation and a settlement that all have to be unwound.
- **Book what was agreed, flag what looks wrong.** The extractor never corrects a fat-fingered price. It records the price that was agreed and flags it for a human.
- **MCP rather than in-process tools.** The reference data is a separate service. The agent, Claude Desktop and any future tool can use it without copying the logic.

## Limits and next steps

- One trade per chat. Real chats often hold several trades, part-fills and trades given up to another counterparty.
- The generator's phrasing is wider than a template, but real chat is messier still: typos, mixed languages, screenshots, and voice-broker recordings.
- Curves are static. A live version would read from the desk's market-data service.
- Next: retrieval over contract terms (GT&Cs, product definitions), multi-trade chats, and posting confirmed tickets to an ETRM sandbox.

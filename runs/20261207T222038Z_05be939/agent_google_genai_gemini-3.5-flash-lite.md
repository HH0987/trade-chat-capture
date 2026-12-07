## agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Chats | 10 (4 real trades) |
| Status accuracy | 100.0% |
| False bookings | 0 (0.0% of chats with no standing trade) |
| Missed trades | 0 |
| Ticket exact match (all fields right) | 75.0% |
| Flag precision / recall | 100.0% / 100.0% |
| Run errors | 0 |
| Completed / failed | 10 / 2 |
| Model calls, tokens in/out | 23, 43,998 / 1,222 |
| Avg seconds per chat | 28.02 |

| Field | Accuracy |
|---|---|
| side | 75.0% |
| product | 100.0% |
| structure | 100.0% |
| tenor | 100.0% |
| volume_lots | 100.0% |
| price | 100.0% |
| counterparty_trader | 100.0% |
| counterparty | 100.0% |

| Scenario | Correct |
|---|---|
| amend_price | 0/1 |
| cancel_refused | 1/1 |
| cancelled | 4/4 |
| discussed | 2/2 |
| fat_finger | 1/1 |
| straight | 1/1 |

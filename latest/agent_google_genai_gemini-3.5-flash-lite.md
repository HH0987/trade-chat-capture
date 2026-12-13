## agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Chats | 60 (50 real trades) |
| Status accuracy | 98.3% |
| False bookings | 0 (0.0% of chats with no standing trade) |
| Missed trades | 0 |
| Ticket exact match (all fields right) | 86.0% |
| Flag precision / recall | 88.2% / 100.0% |
| Run errors | 0 |
| Completed / failed | 60 / 0 |
| Model calls, tokens in/out | 60, 66,819 / 4,499 |
| Avg seconds per chat | 14.14 |

| Field | Accuracy |
|---|---|
| side | 96.0% |
| product | 100.0% |
| structure | 100.0% |
| tenor | 100.0% |
| volume_lots | 100.0% |
| price | 90.0% |
| counterparty_trader | 100.0% |
| counterparty | 100.0% |

| Scenario | Correct |
|---|---|
| amend_price | 2/2 |
| amend_refused | 4/6 |
| amend_volume | 3/4 |
| cancel_redo | 0/1 |
| cancel_refused | 2/3 |
| cancelled | 3/3 |
| discussed | 6/7 |
| fat_finger | 3/3 |
| negotiated | 10/10 |
| off_tick | 3/3 |
| straight | 16/18 |

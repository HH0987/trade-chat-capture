## agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Chats | 60 (50 real trades) |
| Status accuracy | 98.3% |
| False bookings | 0 (0.0% of chats with no standing trade) |
| Missed trades | 0 |
| Ticket exact match (all fields right) | 98.0% |
| Flag precision / recall | 100.0% / 100.0% |
| Run errors | 0 |
| Completed / failed | 60 / 0 |
| Model calls, tokens in/out | 60, 78,159 / 5,222 |
| Avg seconds per chat | 13.12 |

| Field | Accuracy |
|---|---|
| side | 100.0% |
| product | 100.0% |
| structure | 100.0% |
| tenor | 100.0% |
| volume_lots | 100.0% |
| price | 98.0% |
| counterparty_trader | 100.0% |
| counterparty | 100.0% |

| Scenario | Correct |
|---|---|
| amend_price | 2/2 |
| amend_refused | 6/6 |
| amend_volume | 4/4 |
| cancel_redo | 1/1 |
| cancel_refused | 3/3 |
| cancelled | 3/3 |
| discussed | 6/7 |
| fat_finger | 3/3 |
| negotiated | 9/10 |
| off_tick | 3/3 |
| straight | 18/18 |

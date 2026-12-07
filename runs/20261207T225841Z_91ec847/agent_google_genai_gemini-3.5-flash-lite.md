## agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Chats | 60 (50 real trades) |
| Status accuracy | 98.3% |
| False bookings | 0 (0.0% of chats with no standing trade) |
| Missed trades | 0 |
| Ticket exact match (all fields right) | 90.0% |
| Flag precision / recall | 100.0% / 100.0% |
| Run errors | 0 |
| Completed / failed | 60 / 0 |
| Model calls, tokens in/out | 158, 422,475 / 13,210 |
| Avg seconds per chat | 39.74 |

| Field | Accuracy |
|---|---|
| side | 92.0% |
| product | 100.0% |
| structure | 100.0% |
| tenor | 100.0% |
| volume_lots | 98.0% |
| price | 100.0% |
| counterparty_trader | 100.0% |
| counterparty | 100.0% |

| Scenario | Correct |
|---|---|
| amend_price | 2/2 |
| amend_refused | 6/6 |
| amend_volume | 3/4 |
| cancel_redo | 1/1 |
| cancel_refused | 3/3 |
| cancelled | 3/3 |
| discussed | 6/7 |
| fat_finger | 2/3 |
| negotiated | 9/10 |
| off_tick | 3/3 |
| straight | 16/18 |

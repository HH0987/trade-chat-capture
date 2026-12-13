## agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Chats | 43 (35 real trades) |
| Status accuracy | 97.7% |
| False bookings | 0 (0.0% of chats with no standing trade) |
| Missed trades | 0 |
| Ticket exact match (all fields right) | 97.1% |
| Flag precision / recall | 100.0% / 100.0% |
| Run errors | 0 |
| Completed / failed | 43 / 17 |
| Model calls, tokens in/out | 43, 56,184 / 3,683 |
| Avg seconds per chat | 11.74 |

| Field | Accuracy |
|---|---|
| side | 100.0% |
| product | 100.0% |
| structure | 100.0% |
| tenor | 100.0% |
| volume_lots | 100.0% |
| price | 97.1% |
| counterparty_trader | 100.0% |
| counterparty | 100.0% |

| Scenario | Correct |
|---|---|
| amend_price | 2/2 |
| amend_refused | 6/6 |
| amend_volume | 3/3 |
| cancel_refused | 3/3 |
| cancelled | 2/2 |
| discussed | 5/6 |
| fat_finger | 3/3 |
| negotiated | 6/7 |
| off_tick | 1/1 |
| straight | 10/10 |

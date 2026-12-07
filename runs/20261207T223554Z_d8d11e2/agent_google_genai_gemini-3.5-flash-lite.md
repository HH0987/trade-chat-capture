## agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Chats | 12 (6 real trades) |
| Status accuracy | 100.0% |
| False bookings | 0 (0.0% of chats with no standing trade) |
| Missed trades | 0 |
| Ticket exact match (all fields right) | 50.0% |
| Flag precision / recall | 100.0% / 100.0% |
| Run errors | 0 |
| Completed / failed | 12 / 0 |
| Model calls, tokens in/out | 26, 55,709 / 1,683 |
| Avg seconds per chat | 26.31 |

| Field | Accuracy |
|---|---|
| side | 66.7% |
| product | 83.3% |
| structure | 100.0% |
| tenor | 100.0% |
| volume_lots | 100.0% |
| price | 100.0% |
| counterparty_trader | 100.0% |
| counterparty | 100.0% |

| Scenario | Correct |
|---|---|
| amend_price | 0/1 |
| cancel_redo | 0/1 |
| cancel_refused | 1/1 |
| cancelled | 4/4 |
| discussed | 2/2 |
| fat_finger | 0/1 |
| negotiated | 1/1 |
| straight | 1/1 |

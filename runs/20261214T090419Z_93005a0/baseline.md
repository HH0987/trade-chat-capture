## baseline (rules)

| Metric | Value |
|---|---|
| Chats | 150 (116 real trades) |
| Status accuracy | 92.7% |
| False bookings | 7 (20.6% of chats with no standing trade) |
| Missed trades | 4 |
| Ticket exact match (all fields right) | 33.6% |
| Flag precision / recall | 40.0% / 85.0% |
| Run errors | 0 |

| Field | Accuracy |
|---|---|
| side | 90.2% |
| product | 100.0% |
| structure | 100.0% |
| tenor | 100.0% |
| volume_lots | 63.4% |
| price | 47.3% |
| counterparty_trader | 100.0% |
| counterparty | 100.0% |

| Scenario | Correct |
|---|---|
| amend_price | 0/9 |
| amend_refused | 4/15 |
| amend_volume | 0/13 |
| cancel_redo | 0/9 |
| cancel_refused | 1/5 |
| cancelled | 11/11 |
| discussed | 16/23 |
| fat_finger | 7/9 |
| negotiated | 10/20 |
| off_tick | 3/7 |
| straight | 14/29 |

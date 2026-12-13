## Physical deals: correct deals (sanity check)

| Metric | Value |
|---|---|
| Threads | 120 (87 agreed deals) |
| Status accuracy | 100.0% |
| False agreements (booked a deal that wasn't firm) | 0 |
| Missed agreements | 0 |
| Deal exact match (every term right) | 100.0% |
| Recap mismatches caught (precision / recall) | 100.0% / 100.0% |
| Flag precision / recall | 100.0% / 100.0% |
| Threads with evidence problems | 0 |
| Auto-booked, one source | 67 (56%), 0 wrong |
| Auto-booked, two sources agree | 29 (24%), 0 wrong |

| Scenario | Correct |
|---|---|
| chat_only | 22/22 |
| clean_recap | 21/21 |
| laycan_moved | 6/6 |
| not_agreed | 15/15 |
| off_market | 9/9 |
| recap_mismatch | 17/17 |
| subject_failed | 8/8 |
| subject_lifted | 12/12 |
| subject_open | 10/10 |

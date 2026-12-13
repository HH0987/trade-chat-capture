## Physical deals: recap parser only (no model)

| Metric | Value |
|---|---|
| Threads | 120 (87 agreed deals) |
| Status accuracy | 73.3% |
| False agreements (booked a deal that wasn't firm) | 0 |
| Missed agreements | 22 |
| Deal exact match (every term right) | 48.3% |
| Recap mismatches caught (precision / recall) | 0.0% / 0.0% |
| Flag precision / recall | 100.0% / 32.7% |
| Threads with evidence problems | 0 |
| Auto-booked, one source | 48 (40%), 19 wrong |
| Auto-booked, two sources agree | 0 (0%), 0 wrong |

| Scenario | Correct |
|---|---|
| chat_only | 0/22 |
| clean_recap | 21/21 |
| laycan_moved | 0/6 |
| not_agreed | 15/15 |
| off_market | 9/9 |
| recap_mismatch | 0/17 |
| subject_failed | 8/8 |
| subject_lifted | 12/12 |
| subject_open | 0/10 |

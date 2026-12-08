## Physical deals: agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Threads | 39 (30 agreed deals) |
| Status accuracy | 100.0% |
| False agreements (booked a deal that wasn't firm) | 0 |
| Missed agreements | 0 |
| Deal exact match (every term right) | 83.3% |
| Recap mismatches caught (precision / recall) | 83.3% / 100.0% |
| Flag precision / recall | 90.5% / 100.0% |
| Threads with evidence problems | 3 |
| Auto-booked, one source | 21 (54%), 3 wrong |
| Auto-booked, two sources agree | 5 (13%), 0 wrong |
| Completed / failed | 39 / 1 |
| Model calls, tokens in/out | 140, 611,725 / 49,519 |
| Avg seconds per thread | 54.16 |

| Scenario | Correct |
|---|---|
| chat_only | 9/10 |
| clean_recap | 3/5 |
| laycan_moved | 1/2 |
| not_agreed | 5/5 |
| off_market | 2/2 |
| recap_mismatch | 7/8 |
| subject_failed | 2/2 |
| subject_lifted | 3/3 |
| subject_open | 2/2 |

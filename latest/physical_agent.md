## Physical deals: agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Threads | 36 (28 agreed deals) |
| Status accuracy | 100.0% |
| False agreements (booked a deal that wasn't firm) | 0 |
| Missed agreements | 0 |
| Deal exact match (every term right) | 89.3% |
| Recap mismatches caught (precision / recall) | 88.9% / 100.0% |
| Flag precision / recall | 88.9% / 100.0% |
| Threads with evidence problems | 5 |
| Auto-booked, one source | 18 (50%), 2 wrong |
| Auto-booked, two sources agree | 5 (14%), 0 wrong |
| Completed / failed | 36 / 4 |
| Model calls, tokens in/out | 135, 610,306 / 46,067 |
| Avg seconds per thread | 58.67 |

| Scenario | Correct |
|---|---|
| chat_only | 9/10 |
| clean_recap | 4/5 |
| laycan_moved | 2/2 |
| not_agreed | 5/5 |
| off_market | 2/2 |
| recap_mismatch | 5/6 |
| subject_failed | 1/1 |
| subject_lifted | 3/3 |
| subject_open | 2/2 |

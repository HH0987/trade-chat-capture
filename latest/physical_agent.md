## Physical deals: agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Threads | 28 (21 agreed deals) |
| Status accuracy | 100.0% |
| False agreements (booked a deal that wasn't firm) | 0 |
| Missed agreements | 0 |
| Deal exact match (every term right) | 95.2% |
| Recap mismatches caught (precision / recall) | 100.0% / 100.0% |
| Flag precision / recall | 100.0% / 100.0% |
| Threads with evidence problems | 3 |
| Auto-booked, one source | 13 (46%), 1 wrong |
| Auto-booked, two sources agree | 3 (11%), 0 wrong |
| Completed / failed | 28 / 0 |
| Model calls, tokens in/out | 33, 95,982 / 21,217 |
| Avg seconds per thread | 16.4 |

| Scenario | Correct |
|---|---|
| chat_only | 6/6 |
| clean_recap | 3/3 |
| laycan_moved | 1/2 |
| not_agreed | 4/4 |
| off_market | 1/1 |
| recap_mismatch | 7/7 |
| subject_failed | 2/2 |
| subject_lifted | 2/2 |
| subject_open | 0/1 |

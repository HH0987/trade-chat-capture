## Physical deals: agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Threads | 12 (9 agreed deals) |
| Status accuracy | 100.0% |
| False agreements (booked a deal that wasn't firm) | 0 |
| Missed agreements | 0 |
| Deal exact match (every term right) | 66.7% |
| Recap mismatches caught (precision / recall) | 100.0% / 100.0% |
| Flag precision / recall | 80.0% / 100.0% |
| Threads with evidence problems | 0 |
| Auto-booked, one source | 6 (50%), 1 wrong |
| Auto-booked, two sources agree | 2 (17%), 0 wrong |
| Completed / failed | 12 / 28 |
| Model calls, tokens in/out | 41, 176,539 / 15,149 |
| Avg seconds per thread | 52.74 |

| Scenario | Correct |
|---|---|
| chat_only | 1/2 |
| clean_recap | 2/2 |
| laycan_moved | 1/2 |
| not_agreed | 1/1 |
| recap_mismatch | 2/3 |
| subject_failed | 1/1 |
| subject_open | 1/1 |

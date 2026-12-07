## Physical deals: agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Threads | 12 (10 agreed deals) |
| Status accuracy | 100.0% |
| False agreements (booked a deal that wasn't firm) | 0 |
| Missed agreements | 0 |
| Deal exact match (every term right) | 100.0% |
| Recap mismatches caught (precision / recall) | 100.0% / 100.0% |
| Flag precision / recall | 100.0% / 100.0% |
| Threads with evidence problems | 5 |
| Auto-booked, one source | 3 (25%), 0 wrong |
| Auto-booked, two sources agree | 2 (17%), 0 wrong |
| Completed / failed | 12 / 0 |
| Model calls, tokens in/out | 46, 203,792 / 17,039 |
| Avg seconds per thread | 45.7 |

| Scenario | Correct |
|---|---|
| chat_only | 2/2 |
| clean_recap | 4/4 |
| off_market | 2/2 |
| recap_mismatch | 2/2 |
| subject_failed | 1/1 |
| subject_open | 1/1 |

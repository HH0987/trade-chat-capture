## Physical deals: agent (google_genai:gemini-3.5-flash-lite)

| Metric | Value |
|---|---|
| Threads | 10 (8 agreed deals) |
| Status accuracy | 100.0% |
| False agreements (booked a deal that wasn't firm) | 0 |
| Missed agreements | 0 |
| Deal exact match (every term right) | 87.5% |
| Recap mismatches caught (precision / recall) | 100.0% / 100.0% |
| Flag precision / recall | 100.0% / 100.0% |
| Threads with evidence problems | 8 |
| Auto-booked, one source | 0 (0%), 0 wrong |
| Auto-booked, two sources agree | 0 (0%), 0 wrong |
| Completed / failed | 10 / 2 |
| Model calls, tokens in/out | 47, 180,196 / 15,449 |
| Avg seconds per thread | 59.07 |

| Scenario | Correct |
|---|---|
| chat_only | 0/1 |
| clean_recap | 3/3 |
| off_market | 2/2 |
| recap_mismatch | 2/2 |
| subject_failed | 1/1 |
| subject_open | 0/1 |

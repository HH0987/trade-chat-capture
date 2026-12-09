### Retrieval eval (google_genai:gemini-embedding-001)

| | words only | meaning only | hybrid |
|---|---|---|---|
| Topic questions: precision@5 | 42% | 62% | 60% |
| Topic questions: recall@10 | 34% | 48% | 49% |
| ...of which no shared words: precision@5 | 0% | 47% | 47% |
| Cargo lookups: hit@5 | 97% | 100% | 100% |
| Cargo lookups: MRR | 83% | 73% | 93% |

| Question | right | words p@5 | meaning p@5 | hybrid p@5 |
|---|---|---|---|---|
| Which deals fell through because credit or the vessel wasn't approved? | 8 | 40% | 100% | 100% |
| Where did we agree to move the loading dates after the recap went out? | 6 | 100% | 100% | 100% |
| Which negotiations are still waiting on credit sign-off? | 10 | 100% | 20% | 20% |
| Which talks ended with no deal because we couldn't agree? | 15 | 0% | 60% | 20% |
| Who warned that the berth was congested? | 14 | 100% | 80% | 100% |
| Who mentioned travelling to Switzerland? | 9 | 0% | 60% | 60% |
| Which conversations touched on shipping costs? | 9 | 0% | 60% | 60% |
| Who said their operations people were away? | 8 | 0% | 20% | 20% |

**Book agent, end to end** (7/8 answered): 100% of cited conversations are right; cited at least one right conversation for 100% of questions.
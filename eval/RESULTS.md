# GraphRAG evaluation results

Generated 2026-12-28 23:21 by `python -m eval.compare_configs --configs graph_only graph_rag --refresh` from the cached answers.
Answers produced between 2026-12-28T21:58:38 and 2026-12-28T23:21:42 (real Gemini calls, temperature 0 for the agent).

| Metric | rag_only | graph_only | graph_rag |
|---|---|---|---|
| Answers produced | 2026-12-28 21:58 to 22:04 | 2026-12-28 23:07 to 23:13 | 2026-12-28 23:13 to 23:21 |
| Questions answered (of 50) | 50 | 50 | 50 |
| Correct, all questions | 86% | 56% | 90% |
| Correct, 30 existing questions | 97% | 27% | 87% |
| Correct, 20 graph questions | 70% | 100% | 95% |
| Expected names found (7 list questions, recall) | 93% | 100% | 95% |
| Grounding rate (verified ids and numbers) | 100% of 91 | 100% of 112 | 100% of 135 |
| Answers with every check verified | 100% | 100% | 100% |
| Refusal correct (10 questions to refuse) | 100% | 100% | 100% |
| False refusals (40 answerable questions) | 5% | 52% | 8% |
| Average latency per answer | 3.6 s | 7.7 s | 9.8 s |
| Average tokens per answer (input + output) | 2 487 | 2 057 | 3 637 |
| Average Gemini calls per answer | 1.4 | 1.6 | 2.0 |

- rag_only: the existing pipeline (`graph.py`); graph_only: agent, 3 graph tools, grounding computed but not enforced; graph_rag: agent, 4 tools, grounding enforced (one retry, then refusal).
- Correctness, existing questions: `evaluate_answers.score` (every expected fact in the answer; refusal for the 5 questions to refuse). Graph questions: every expected name or number in the answer, no course of another semester or option (lists), refusal for the 5 trick questions. Text matching, no LLM judge.
- Grounding rate: checks of `agent/grounding.py` on the non-refused answers (each cited id exists; each number of hours or credits matches a cited source). rag_only's [n] citations are mapped to their passages first.
- Per-question results: `eval/results.json`.

# GraphRAG evaluation results

Generated 2026-12-28 22:04 by `python -m eval.compare_configs` from the cached answers.
Answers produced between 2026-12-28T21:36:02 and 2026-12-28T22:04:53 (real Gemini calls, temperature 0 for the agent).

| Metric | rag_only | graph_only | graph_rag |
|---|---|---|---|
| Questions answered (of 50) | 50 | 50 | 50 |
| Correct, all questions | 86% | 52% | 88% |
| Correct, 30 existing questions | 97% | 20% | 80% |
| Correct, 20 graph questions | 70% | 100% | 100% |
| Expected names found (7 list questions, recall) | 93% | 100% | 100% |
| Grounding rate (verified ids and numbers) | 100% of 91 | 100% of 121 | 100% of 145 |
| Answers with every check verified | 100% | 100% | 100% |
| Refusal correct (10 questions to refuse) | 100% | 100% | 100% |
| False refusals (40 answerable questions) | 5% | 52% | 8% |
| Average latency per answer | 3.6 s | 12.3 s | 14.1 s |
| Average tokens per answer (input + output) | 2 487 | 1 977 | 3 206 |
| Average Gemini calls per answer | 1.4 | 1.7 | 2.1 |

- rag_only: the existing pipeline (`graph.py`); graph_only: agent, 3 graph tools, grounding computed but not enforced; graph_rag: agent, 4 tools, grounding enforced (one retry, then refusal).
- Correctness, existing questions: `evaluate_answers.score` (every expected fact in the answer; refusal for the 5 questions to refuse). Graph questions: every expected name or number in the answer, no course of another semester or option (lists), refusal for the 5 trick questions. Text matching, no LLM judge.
- Grounding rate: checks of `agent/grounding.py` on the non-refused answers (each cited id exists; each number of hours or credits matches a cited source). rag_only's [n] citations are mapped to their passages first.
- Per-question results: `eval/results.json`.

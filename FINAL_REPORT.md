# ENICarthage GraphRAG Agent: final report

Branch `graphrag-agent` (9 commits on top of `langgraph`), merged into `main` and pushed to GitHub. Every number below comes from a real run on 2026-12-28;
the command is given next to it.

## 1. What was built

1. A **Neo4j knowledge graph** of the 4 study plans (`kg/load_graph.py`): 341 courses, 128 UEs, 21 semesters, 6 options
   or paniers, 503 passages, 12 documents, parsed back from the RAG's `chunks.json` (341 of 341 course chunks parse).
2. **Idempotent loading** with `MERGE` and one uniqueness constraint per label; loading twice gives the same counts.
3. An **MCP server** (`mcp_server/server.py`, official `mcp` SDK 2.3) with 4 tools: `list_courses`, `get_course_info`,
   `get_ue`, `search_documents` (the existing retriever). Every result carries node ids or passage ids.
4. A **LangGraph agent** (`agent/graph_agent.py`) where Gemini picks the tools through the MCP client (stdio), at most 6
   tool calls, and answers in French citing `[node:id]` / `[passage:id]`, or refuses.
5. A **grounding check** (`agent/grounding.py`): cited ids must exist, cited numbers of hours/credits must match the
   cited source; one retry with feedback, then refusal; failures logged.
6. An **evaluation** of 3 configurations on 50 questions with real Gemini calls, cached (`eval/compare_configs.py`).
7. **Packaging**: `POST /agent/ask` in the existing FastAPI app (tested live), `docker compose up --build` for Neo4j +
   loader + API (verified: build, graph load, `/health`; an answer inside Docker was blocked by the Gemini quota).
8. The existing RAG (`/ask`) is unchanged; 240 tests pass (`pytest`, plus 1 xfailed that predates this work).

## 2. Results

After the archive-filter fix: `python -m eval.compare_configs --configs graph_only graph_rag --refresh` (both agent
configurations re-asked from scratch, answers on 2026-12-28 between 23:07 and 23:21); rag_only unchanged, its answers
come from the first run `python -m eval.compare_configs` (21:58 to 22:04). Copied from `eval/RESULTS.md`:

| Metric | rag_only | graph_only | graph_rag |
|---|---|---|---|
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

**Before / after the fix (graph_rag):** all questions 88% → 90%; existing questions 80% → 87%; graph questions
100% → 95% (worse); list recall 100% → 95% (worse); tokens 3 206 → 3 637 (worse, 8 passages per search instead of
5); false refusals 8% → 8%; latency 14.1 s → 9.8 s (Gemini's response time varied between runs, not a result of
the fix). Fixed: the 2017 brochure question, both coefficient questions, the PFE confidentiality question. New
errors: the forum and "rentrée" questions (the model added "ENICarthage" to its query, which retrieves regulation
articles instead of the calendar) and the GSIL options (answered from the regulation's "Systèmes de Production"
instead of the graph's full option name). The first run is kept in `eval/results_before_fix.json`.

Three honest conclusions:

1. **What the graph improves: structural questions.** On the 20 graph questions (lists, counts, options), the RAG is
   right 70% of the time and graph_rag 95% (graph_only 100%). The RAG's errors are exactly what a graph is for: it
   counted 3 courses in UE TC.10 (there are 4) and 1 in UE.2.7 (there are 5), because it only sees the top chunks.
2. **What it does not improve yet: the document questions.** On the 30 existing questions graph_rag is at 87% vs 97%
   for the RAG. 3 of its 4 remaining errors come from searching with the model's rewording instead of the student's
   words (forum, rentrée, "anciennes options avant 2026"). Overall the gain is small: 90% vs 86%. The grounding check
   never fired in either run (0 failures, 0 retries): it is proven by unit tests, not by this evaluation.
3. **The cost is real:** 2.7 times the latency (9.8 s vs 3.6 s) and 1.5 times the tokens per answer (3 637 vs
   2 487), with 2.0 Gemini calls per answer instead of 1.4. A router (graph questions to the agent, the rest to the
   RAG) is the obvious next step; it is not built.

## 3. CV bullets

English:
- Built a GraphRAG agent (LangGraph, Neo4j, MCP, Gemini) over 12 official school documents: a knowledge graph of 341
  courses in 4 programs loaded idempotently from my RAG pipeline, exposed through an MCP server with 4 tools, and a
  grounding check that verifies every cited source id and number before answering.
- Evaluated 3 configurations on 50 questions with real API calls: on structural questions the graph raised
  correctness from 70% to 95% (90% vs 86% overall) with 100% correct refusals, at 2.7 times the latency; found and
  fixed a retrieval filter bug through the evaluation; 240 pytest tests, Docker Compose and FastAPI.

Français :
- Conception d'un agent GraphRAG (LangGraph, Neo4j, MCP, Gemini) sur 12 documents officiels de l'école : graphe de
  connaissances de 341 matières dans 4 filières chargé de façon idempotente depuis mon pipeline RAG, exposé par un
  serveur MCP de 4 outils, avec une vérification qui contrôle chaque source citée et chaque nombre avant de répondre.
- Évaluation de 3 configurations sur 50 questions avec de vrais appels API : sur les questions structurelles, le
  graphe fait passer la justesse de 70 % à 95 % (90 % contre 86 % au total) avec 100 % de refus corrects, pour une
  latence 2,7 fois plus élevée ; bug de filtre de recherche détecté et corrigé grâce à l'évaluation ; 240 tests
  pytest, Docker Compose et FastAPI.

## 4. The 15 most likely interview questions

1. **Why a graph if you already have a RAG?** Retrieval returns the top k similar chunks; a question like "how many
   courses in UE TC.10" needs all of them and an exact count. The graph answers it with one query. Measured on the 20
   graph questions: RAG 70%, graph_rag 95%, graph_only 100%.
2. **Where does the graph data come from?** From the RAG's own `chunks.json`, parsed with a regex: one extraction, so
   the graph and the RAG cannot disagree, and passage ids are the chunk ids. A test checks 341 of 341 chunks parse.
3. **How is a node identified?** By my own readable `id` (`informatique/s2/ue-tc-8/...`), not Neo4j's internal id,
   which can change on reload. One Matiere per program, semester, UE and name, because the same name has different
   hours in different programs.
4. **What does idempotent mean here, and how?** Running the loader twice gives the same graph: `MERGE` creates only
   what is missing, a uniqueness constraint per label blocks duplicates, `SET n += props` updates properties. Tested.
5. **What is MCP and why use it?** A standard protocol between an LLM application and its tools. The agent only knows
   what the server announces (`list_tools`); the same server works with any MCP client (Inspector, Claude Desktop).
6. **Why stdio and not HTTP?** One client, same container: the agent starts the server as a subprocess. HTTP would add
   a service and a port for nothing. Cost: the subprocess loads the embedding model a second time.
7. **How does the agent decide which tool to call?** Gemini function calling: the tool schemas come from MCP, the model
   returns a function call, LangGraph runs it and sends the result back, up to 6 calls, then forces an answer.
8. **What does the grounding check verify?** Each `[node:id]` exists in Neo4j, each `[passage:id]` was returned by a
   tool, each number of hours or credits equals a value of a source cited in its sentence. On failure: one retry with
   the errors as feedback, then the refusal.
9. **What can it not catch?** A real value with the wrong meaning (the UE coefficient given for a course coefficient
   happened twice in the first run), wrong names, numbers without a unit, sums. In both runs it never fired, so its value is shown by
   unit tests only.
10. **How did you evaluate?** 3 configurations, 50 questions, real Gemini calls cached per configuration and question.
    The 30 existing questions use the grading the RAG already had; the 20 graph questions have expected answers
    computed by Cypher queries stored next to them, never written by hand.
11. **Why no LLM-as-judge?** Text matching is free, deterministic and testable. Its limit: a correct answer worded
    differently counts as wrong, so the numbers are a lower bound and the doubtful cases must be read.
12. **Why is the agent worse on the existing questions?** The agent rewrites the student's question into a search
    query. First run: the archive filter read only that rewording ("En 2017" became "2017"), so the 2017 brochure was
    never searched. Fixed: the agent now passes the student's question to the tool (hidden from the model) for the
    filter and for k. What remains (87% vs 97%): retrieval itself still uses the rewording, which sometimes misses
    what the student's words find (adding "ENICarthage" retrieves regulation articles instead of the calendar).
13. **What does it cost?** 9.8 s and 3 637 tokens per answer for graph_rag vs 3.6 s and 2 487 for the RAG, measured.
    Free tier: a rate limiter (one call every 4 s), model fallback and backoff on 429/5xx.
14. **How do you avoid inventing data?** Blank PDF cells stay null, never 0; credits and coefficient stay one property
    because they are one column; a wrongly extracted UE name (Mécatronique UE 3.6*) is not loaded and is documented.
15. **What would you do next?** Route questions (graph questions to the agent, the rest to the RAG), also search with
    the student's own words and merge the passages (tried on 15 questions before the daily Gemini quota ran out: the
    forum question was fixed, the "rentrée" one was not; not measured, so not shipped), fix the UE 3.6* extraction with a before /
    after retrieval evaluation (TODO.md), and have the graph questions reviewed by a second person.

## 5. What you must review yourself

- **`eval/graph_questions.json`**: the wording of the 20 questions was written by me (Claude); the expected answers
  are computed by the stored Cypher. Check that each query really answers its question. Points to look at: the
  "options of GSIL" question expects the full name "Management des Systèmes de Production et Service (MSPS)" (an
  answer saying only "MSPS" would count as wrong); count questions accept any place the number appears; the 5 trick
  questions (semester 7, "Chimie organique", "Deep Learning quantique", option "Biologie marine", "Génie Civil").
- **`DECISIONS.md`**, the 6 sections "GraphRAG agent: ..." (2026-12-28): every choice I made without asking you.
- **The grading of the existing questions for the agent** uses `facts_ok` only (the expected facts are in the
  answer, or the refusal); the `cited_ok` part of `evaluate_answers.score` is computed but not used for correctness.
- **The grounding check never fired on the 150 real answers.** The 100% grounding rate is real but does not
  distinguish the configurations; do not present it as a measured improvement.
- **Docker:** the build failed twice earlier on 2026-12-28 (npm ECONNRESET, pip timeout, huggingface.co down), then
  passed at the retry. `docker compose up --build -d` was verified: graph loaded by kg-loader (exit 0), `/health` ok,
  `/agent/ask` reached Gemini but got 429 (free daily quota used by the evaluation). Check one real answer in Docker
  the next day: `docker compose up --build -d`, then POST `/agent/ask` on http://localhost:8000/docs.
- **Gemini's 429 "quota exceeded" is shown to the student as "servers overloaded" (503)**: the error mapping of the
  existing API treats every 429 from Google the same way. Not changed.
- **`.env`**: I added `NEO4J_URI`, `NEO4J_USER` and a random 24-character `NEO4J_PASSWORD` (never printed, gitignored).
- **Tests were run with `HF_HUB_OFFLINE=1`** because of the same network problem (the model is in the local cache).
- **`TODO.md`**: the Mécatronique UE 3.6* fix, to do as a separate commit with the retrieval evaluation before/after.
- `main` and `graphrag-agent` are pushed to https://github.com/arijchabbouh/rag-assistant (public).

## 6. Demo in 2 minutes

```powershell
# 1. Neo4j and the graph (10 s if the image is already pulled)
docker compose up -d --wait neo4j
python -m kg.load_graph                      # node and relation counts

# 2. One question through the agent, in the terminal (about 10 s)
$env:HF_HUB_OFFLINE = "1"
python -m agent.graph_agent "Combien de matières contient l'UE TC.10 du semestre 2 en Informatique ?"
#    -> 4 courses, each cited [node:...], grounding verified; the RAG answered 3 on the same question

# 3. The API: http://localhost:8000/docs, try POST /agent/ask and POST /ask side by side
uvicorn api:app --port 8000

# 4. The results without any API call
python -m eval.compare_configs --report
```

In the Neo4j browser (http://localhost:7474, user `neo4j`, password from `.env`):

```cypher
MATCH p=(:Filiere {id:'gsil'})-[:A_SEMESTRE]->(:Semestre {numero:5})-[:A_OPTION]->(:Option)-[:CONTIENT_UE]->(:UE) RETURN p
```

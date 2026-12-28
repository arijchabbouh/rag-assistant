# ENICarthage documents assistant (RAG)

A chat assistant that answers students' questions from the school's official documents
(study plans, academic calendar, student guide, internship forms). Every answer **cites its source**
(file and page), and the assistant **refuses to answer** when the documents don't contain the information.

A **GraphRAG agent** (branch `graphrag-agent`) adds a Neo4j graph of the study plans, an MCP server and a grounding
check that verifies every cited fact before answering: see [GraphRAG agent](#graphrag-agent-neo4j-knowledge-graph--mcp--grounding-check).

> **Status: ready for deployment, not deployed.** The app runs on a local machine only; it is not online.
> A container image is ready and was tested locally (see [Deployment](#deployment)).

![Demo: a question is typed, the answer comes as a table with citations, and clicking citation [1] opens its source](docs/demo.gif)

*20-second recording of a real session on a local machine (2026-11-16, real Gemini answer); the pauses on the
table and on the source are held longer so they can be read.*

## How it works

```
 PREPARATION (once, offline)
 ┌────────────┐   ┌──────────────────────────────┐   ┌──────────────────────┐
 │ documents/ │──▶│ chunk_documents.py           │──▶│ chunks.json          │
 │ PDF, DOCX  │   │ study plan → 1 line / course │   │ text, source, page,  │
 └────────────┘   │ calendar   → 1 line / event  │   │ status (actuel /     │
       ▲          │ guide      → 1 chunk/article │   │ archive)             │
       │          │ other      → 800-char pieces │   └──────────┬───────────┘
 documents_       └──────────────────────────────┘              │
 status.json                                         embed_chunks.py
 (actuel/archive)                                   (multilingual-e5-small)
                                                                ▼
                                                     ┌──────────────────────┐
                                                     │ embeddings.npy       │
                                                     │ 384 numbers / chunk  │
                                                     └──────────┬───────────┘
 EACH QUESTION (React → api.py, or app.py)                      │
 ┌──────────┐   ┌─────────────────────┐   ┌─────────────────────▼──────────┐
 │ question │──▶│ clean-up            │──▶│ retrieve (build_prompt.py)     │
 └──────────┘   │ CAPS, accents,      │   │ cosine similarity              │
                │ typos, CC/SR/PFE... │   │ 8 chunks, 25 for "list all"    │
                └─────────────────────┘   │ archived docs left out unless  │
                                          │ the question asks about the past│
                                          └─────────────────────┬──────────┘
                                                                ▼
 ┌─────────────────────────────┐   ┌──────────────────────────────────────┐
 │ answer + cited file / page  │◀──│ Gemini: rules + numbered excerpts    │
 │ (React or Streamlit chat)   │   │ "answer only from the excerpts, cite │
 └─────────────────────────────┘   │ [n], otherwise say you don't know"   │
                                   └──────────────────────────────────────┘
```

## Install and run (Windows, PowerShell)

The school documents are **not** included in the repository. Put your own PDFs in a `documents/` folder.
File names matter: study plans start with `PE_`, the calendar with `Calendrier`, the guide with `Guide_`
(any other file is cut into plain text pieces).

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # cmd.exe: .venv\Scripts\activate.bat
pip install -r requirements.txt

python chunk_documents.py           # documents/ -> chunks.json
python embed_chunks.py              # chunks.json -> embeddings.npy (downloads the model the first time)
```

If PowerShell refuses to run `Activate.ps1`, run once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

Get a free Gemini API key from Google AI Studio, then:

```powershell
Copy-Item .env.example .env
notepad .env                        # GEMINI_API_KEY=your_key
```

Then start **one** of the two interfaces.

**React interface (recommended)**: two terminals. Needs Node.js 20.19+ or 22.12+.

```powershell
# terminal 1, project folder, .venv activated
uvicorn api:app --port 8000

# terminal 2
cd frontend
npm install                         # first time only
npm run dev                         # opens http://localhost:5173
```

**Streamlit interface (older, kept for now)**: one terminal.

```powershell
streamlit run app.py                # opens http://localhost:8501
```

Command line, without the interface:

```powershell
python ask.py "quand est le forum des entreprises"
python build_prompt.py "ta question"   # shows the retrieved chunks, writes prompt.txt, no API call
python evaluate.py                     # retrieval scores, no API call
python evaluate.py --compare           # the three search modes side by side (see Search modes)
python evaluate_answers.py --mode semantic   # answers of the full pipeline, REAL Gemini calls (see Answer evaluation)
```

## HTTP API (FastAPI)

`api.py` exposes the same pipeline as the Streamlit app (`followup.ask_with_context`), for a web front end.

```powershell
uvicorn api:app --reload --port 8000
```

The embedding model and `embeddings.npy` are loaded once at startup. Interactive docs, where you can
also try each endpoint: http://localhost:8000/docs

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/health` | none | `{status, chunks, model_loaded}` |
| POST | `/ask` | `{question, previous}`: question 1 to 500 characters, `previous` = the student's last question or `null` | `{answer, sources: [{n, source, file, page, text}], corrected_query}` |
| POST | `/feedback` | `{question, answer, comment}` | `201 {saved: true}`. Adds a timestamped JSON line to `feedback.jsonl` (not in git) |

- `sources[].n` is the `[n]` number cited in the answer. Only the excerpts that the answer cites are returned.
- `sources[].source` is the document's readable title (`titre` in `documents_status.json`), or its file
  name when it has none; `sources[].file` is always the file name.
- `corrected_query` is the question after the CAPS/accent/typo fixes, or `null` if nothing changed.
- Errors: `422` invalid body, `429` more than 20 requests per minute from the same IP, `503` Gemini
  unavailable (limit reached or servers busy; `detail` is a French message to show to the student),
  `500` anything else (generic message; the details are only in the server logs).
- The web page is served by the API itself at `/` when `frontend/dist/` exists (`npm run build`), so in
  production the page and the API share one origin. In development, Vite forwards `/ask`, `/feedback` and
  `/health` to the API (same origin too).
- CORS is only needed for a page on **another** origin: `ALLOWED_ORIGINS` in `.env`, comma-separated
  (default `http://localhost:5173`).

Example with curl (Git Bash). For questions with accents, prefer the `/docs` page: on Windows, accented
characters typed on the command line are not always sent as UTF-8, and the API then answers
`400 There was an error parsing the body`.

```bash
curl -X POST http://localhost:8000/ask -H "Content-Type: application/json" \
     -d '{"question": "quand est le forum des entreprises ?", "previous": null}'
```

```json
{"answer": "Le forum des entreprises a lieu le 17 novembre pour l'année universitaire 2026-2027 [1].",
 "sources": [{"n": 1, "source": "Calendrier universitaire 2026-2027",
              "file": "Calendrier_de_l'Année_Universitaire_26-27_1_1.pdf", "page": 1,
              "text": "Calendrier de l'année universitaire 26-27 — 17-nov Forum des entreprises"}],
 "corrected_query": null}
```

Tests (retrieval is real and needs `chunks.json` + `embeddings.npy`; Gemini is replaced by a fake):

```powershell
python -m pytest -q
```

## LangGraph (branch `langgraph`)

`graph.py` runs the same pipeline as a LangGraph `StateGraph`: `retrieve` -> `generate` -> (refusal, first try)
`rephrase_and_retrieve` -> `generate` -> `finalize`. Each node calls the existing functions
(`followup.select_chunks`, `build_prompt`, `ask.generate`, `ask.retry_question`, `ask.cited_sources`...), so search
modes, the archive bypass, follow-ups, model fallback and timeout are unchanged. `tests/test_graph.py` checks that
the graph gives exactly what `followup.ask_with_context` gives (answer, cited chunks, and the same prompts sent to
Gemini in the same order) in 7 scenarios, for a follow-up and in two search modes.

`api.py` uses the graph by default (`USE_LANGGRAPH=1`); `USE_LANGGRAPH=0` uses `ask_with_context`; the `/ask` response
is the same (tested). `langgraph` 1.2.24 brings `langsmith`, which sends nothing unless `LANGSMITH_TRACING` is set.

## GraphRAG agent (Neo4j knowledge graph + MCP + grounding check)

A second way to answer, next to the RAG: an agent that combines a **Neo4j graph of the study plans** with the
existing document search, reaches both through an **MCP server**, and **checks every cited source and number against
the graph** before answering. The RAG above (`/ask`) is unchanged.

### Architecture

```mermaid
flowchart LR
    U[Student] -->|POST /agent/ask| API[FastAPI api.py]
    U -->|POST /ask| RAG[existing RAG graph.py]
    API --> AG[LangGraph agent<br/>agent/graph_agent.py]
    AG <-->|function calling| G[Gemini]
    AG <-->|MCP over stdio| MCP[MCP server<br/>mcp_server/server.py]
    MCP -->|list_courses, get_course_info, get_ue| N[(Neo4j<br/>study-plan graph)]
    MCP -->|search_documents| R[existing retriever<br/>build_prompt.retrieve]
    AG --> GC[grounding check<br/>agent/grounding.py]
    GC -->|ids and numbers| N
    C[chunks.json] -->|kg/load_graph.py, MERGE| N
    C --> R
```

What the graph looks like, drawn from the running Neo4j by `python docs/make_graph_images.py` (real nodes,
nothing hand-drawn): the schema with the number of nodes per label, then a small real subgraph (Informatique
semester 5: one tronc-commun UE, the panier SI, and the two passages that mention Big Data).

![Graph schema: labels and relation types](docs/graph_schema.png)

![Real subgraph: Informatique semester 5](docs/graph.png)

1. **Graph** (`kg/load_graph.py`): the 341 course chunks of `chunks.json` are parsed back into
   `(Filiere)-[:A_SEMESTRE]->(Semestre)-[:CONTIENT_UE]->(UE)-[:CONTIENT]->(Matiere)`, options and paniers as
   `(Semestre)-[:A_OPTION]->(Option)-[:CONTIENT_UE]->(UE)`, plus `(Passage)-[:EXTRAIT_DE]->(Document)` and
   `(Passage)-[:MENTIONNE]->(Matiere)`. Idempotent (`MERGE` + one uniqueness constraint per label). Counts printed
   by `python -m kg.load_graph` on 2026-12-28: 4 Filiere, 21 Semestre, 6 Option, 128 UE, 341 Matiere, 12 Document,
   503 Passage; 682 MENTIONNE, 503 EXTRAIT_DE, 341 CONTIENT, 128 CONTIENT_UE, 21 A_SEMESTRE, 6 A_OPTION.
2. **MCP server** (`mcp_server/server.py`, official `mcp` SDK 2.3): 4 tools, each returning JSON with its source ids
   (graph node ids, passage ids = chunk ids). Details below.
3. **Agent** (`agent/graph_agent.py`): Gemini decides which tools to call (at most 6 per question), then answers in
   French citing `[node:<id>]` or `[passage:<id>]`, or refuses with "Je ne trouve pas cette information dans les
   documents officiels.". `agent/llm.py`: rate limiter (one call every 4 s), model fallback, retries with backoff,
   one log line per call with tokens and latency.
4. **Grounding check** (`agent/grounding.py`): every `[node:id]` must exist in Neo4j, every `[passage:id]` must have
   been returned by a tool, every number of hours or credits must be a value of a source cited in its sentence.
   On failure: one retry with the failures as feedback, then the refusal. Failures are logged to
   `logs/grounding_failures.jsonl`.

### Run

Everything with Docker (needs `.env` with `GEMINI_API_KEY` and `NEO4J_PASSWORD`, plus `chunks.json` and
`embeddings.npy`):

```powershell
docker compose up --build        # neo4j, then kg-loader (loads the graph, exits), then the API on http://localhost:8000
```

Verified on 2026-12-28 (`docker compose up --build -d`): the image builds (npm, pip, embedding model download),
`kg-loader` loads the graph (same counts as above) and exits with code 0, the API answers `GET /health` with
`{"status":"ok","chunks":503,"model_loaded":true}`, and `POST /agent/ask` reached Gemini from the container. The
answer itself was not checked inside Docker: Gemini's free daily quota was used up by the evaluation (429 on both
models, returned as 503). The same request worked earlier with the API run locally (below). The first build takes
about 10 minutes (PyTorch CPU, the Python packages, the model); later builds reuse the cache.

To check it yourself when the quota is back (next day):

```powershell
docker compose up --build -d
curl.exe http://localhost:8000/health
# then POST /agent/ask on http://localhost:8000/docs
docker compose down                # keeps the graph volume; "down -v" deletes it
```

Or locally (venv activated, `.env` filled):

```powershell
docker compose up -d --wait neo4j
python -m kg.load_graph                                    # prints the counts above
python -m agent.graph_agent "Quelles sont les matières du semestre 3 en Informatique ?"
uvicorn api:app --port 8000                                # then POST /agent/ask, or try it on http://localhost:8000/docs
```

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/agent/ask` | `{question}` (1 to 500 characters) | `{answer, refused, citations: [{type, id}], grounding: {status, verified, total, failures}, retried, latency_seconds, tokens: {input, output}, llm_calls, tool_calls}` |

`grounding.status` is `verified`, `failed_then_refused` (the check failed twice, the answer was replaced by the
refusal) or `not_checked` (the answer is a refusal). Errors as for `/ask`: 422, 429, 503 (Gemini unavailable), 500.
The agent and its MCP subprocess start on the first `/agent/ask` call.

### Results

Measured on 2026-12-28 with real Gemini calls (models `gemini-3.1-flash-lite` then `gemini-3.5-flash` as fallback,
retrieval mode `semantic`): 50 questions = the 30 of `eval_answers.json` (5 to refuse) + 20 graph questions generated
from the graph (`eval/graph_questions.json`, expected answers computed by Cypher, 5 trick questions). Full table and
method: [eval/RESULTS.md](eval/RESULTS.md).

Commands: `python -m eval.compare_configs` (first run, all three configurations, answers 21:36 to 22:04), then, after
the archive-filter fix, `python -m eval.compare_configs --configs graph_only graph_rag --refresh` (both agent
configurations re-asked from scratch, answers 23:07 to 23:21; rag_only did not change, so its cached answers of the
first run are reused). The first run's table is kept in `eval/results_before_fix.json`.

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

**Before / after the fix (graph_rag):** correct on all questions 88% → 90%, on the 30 existing questions 80% → 87%,
on the 20 graph questions 100% → **95% (worse)**, list recall 100% → **95% (worse)**, tokens per answer 3 206 →
**3 637 (worse: 8 passages per search instead of 5)**, false refusals 8% → 8%, latency 14.1 s → 9.8 s (not caused
by the fix: Gemini's own response time varied between the runs). graph_only: 52% → 56% overall.

The fix (details in DECISIONS.md, "GraphRAG agent: archive filter fix"): `search_documents` now receives the
student's original question from the agent (hidden from the model) and uses it for the archive filter and to choose
the number of passages exactly like the RAG (8, or 25 for "all the..." questions); the UE's coefficient is returned
as `coefficient_ue` and the prompt says a course's coefficient is its `credits_coefficient`.

What the per-question answers show (`eval/results.json`, `answer_runs/compare/`):

- **Fixed by this change (graph_rag):** the 2017 brochure question (archive filter), both coefficient questions
  (Lean Management 2, Programmation Java 3,5, no longer the UE's coefficient), and the PFE confidentiality question.
- **New errors, not caused by the archive filter:** "Quand a lieu le forum des entreprises ?" and "C'est quand la
  rentrée ?" are now refused: the model added "ENICarthage" to its search query, and since every document names the
  school, the 8 passages returned are regulation articles, not the calendar. The GSIL options question was answered
  from the regulation (passage 183: "Systèmes de Production") instead of the graph ("Management des Systèmes de
  Production et Service (MSPS)"): a real wording difference between two official documents, counted wrong by the
  text match.
- **Still wrong:** "quelles étaient les anciennes options avant 2026" (the archive is searched now, but the agent's
  short query does not rank the 2017 brochure in the top 8; the RAG finds it at rank 8 with the student's words)
  and the paniers answer without "choose 6".
- **The graph fixes structural questions.** rag_only got 6 of the 20 graph questions wrong: wrong counts ("UE TC.10
  contains 3 courses", the graph has 4; "UE.2.7 contains 1 course", it has 5), incomplete lists (Mécatronique
  semester 1, option Logistique), one refusal ("how many UEs in semester 1"), and the GSIL options named loosely.
- **The graph alone is not enough:** graph_only refused 52% of the answerable questions (calendar, internship,
  guide questions have no graph tool). graph_rag brings it back to 8%.
- **graph_rag is still below rag_only on the 30 existing questions (87% vs 97%).**
- **The grounding check did not fire:** 0 failures and 0 retries in both runs (`logs/compare_configs.log`), so the
  100% grounding rate does not separate the configurations. It catches invented ids and wrong numbers in the unit
  tests (`tests/test_grounding.py`); it cannot catch a real value used with the wrong meaning (the coefficient case:
  the number was a property of the cited UE).
- **Cost:** graph_rag takes 2.7 times the latency of rag_only (9.8 s vs 3.6 s per answer) and 1.5 times the tokens
  (3 637 vs 2 487), with 2.0 Gemini calls per answer instead of 1.4.

### MCP server

| Tool | Arguments | Returns |
|---|---|---|
| `list_courses` | `filiere` (id, name or words: "gsil", "génie informatique"), `semestre` (1 to 5), `option` (optional: "Logistique", "Panier SI") | the courses of the semester (one list per plan version), with UE, option, credits, total hours, node and passage ids |
| `get_course_info` | `matiere` (exact name, or the same without accents/case, or part of it) | every matching course in every program: hours (C.I, TD, Pr/TD, Projet, TP, total), credits, evaluation, UE, option, ids |
| `get_ue` | `matiere` | the UE containing the course (code, name and `coefficient_ue`, the UE's own coefficient, when known) and all its courses with their `credits_coefficient` |
| `search_documents` | `question`, `k` (1 to 25, default as the RAG: 8, or 25 for "all the..." questions), `student_question` (filled by the agent, hidden from the model) | the k passages of the existing retriever (`build_prompt.retrieve`), with `passage_id`, document, page, text; archived documents only when the student's question asks about the past |

A wrong input gives `{"error": "...", ...}` with the valid choices (programs, semesters, options, close course
names), never an exception. Run it alone (an MCP client normally starts it itself):

```powershell
python -m mcp_server.server            # waits for MCP messages on stdin; Ctrl+C to stop
```

Connect it to an MCP client: the client starts the command above. For example the MCP Inspector (Node.js), or any
client configured with a JSON entry like this one (Claude Desktop's `claude_desktop_config.json` uses this format):

```powershell
npx @modelcontextprotocol/inspector .venv\Scripts\python.exe -m mcp_server.server
```

```json
{"mcpServers": {"enicarthage": {
  "command": "C:\\path\\to\\rag-assistant\\.venv\\Scripts\\python.exe",
  "args": ["-m", "mcp_server.server"],
  "cwd": "C:\\path\\to\\rag-assistant"}}}
```

Neo4j must be running and `NEO4J_PASSWORD` set in `.env`. `search_documents` loads the embedding model on its first
call (a few seconds). Offline (no access to huggingface.co), set `HF_HUB_OFFLINE=1`: the model is then read from the
local cache.

### Known gaps of the graph

The data is missing or wrong in `chunks.json`, so it is not loaded:

- **Mécatronique UE 3.6\*** has no name in the graph. The PDF splits it into 4 optional sub-units (Systèmes de
  transmission, Commandes évoluées, Systèmes industriels, Electrotechnique avancée), but the extraction gives all
  8 courses the first name. The RAG has the same error. Fix planned in [TODO.md](TODO.md).
- **Credits and coefficient** are one column in the PDFs, so one property (`credits_coefficient`); 7 courses have
  it empty and it stays empty.
- **Semester 6 (PFE) and internships** are not in the graph: those rows have no hours and no course structure.
- **GS Infotroniques semester 5** exists in two versions in the PDF (pages 5 and 6, "appliqué pour AU 24-25" and
  "AU 25-26"). The page decides the version (`VERSIONS` in `kg/load_graph.py`): two Semestre nodes.

### Limitations of the agent

- **The grounding check covers ids and numbers with a unit** (hours, credits/coefficient). A wrong course name, a
  wrong semester or a number without a unit ("8 matières", a table cell) is not detected.
- **Sums are refused by the check**: "135 h for the semester" is not a value of any node, so it fails.
- **Correctness is measured by text matching**: an abbreviated course name or a number written in words counts as
  wrong. The 20 graph questions were generated by Claude from the graph and are not reviewed yet.
- **Cost**: the agent makes several Gemini calls per question (tool choice, answer, sometimes a retry); see the
  tokens and latency in the results table.
- **The search query is the model's rewording.** The student's question decides the archive filter and the number
  of passages, but the passages are retrieved with the model's query, which sometimes misses what the student's
  words find (see the results above).
- **One MCP subprocess per API process**, which loads the embedding model a second time (memory).
- **Free Gemini tier**: the evaluation is paced at one call every 4 s; a quota error skips the question (it is not
  cached and is asked again on the next run).

## Web interface (React)

`frontend/` is a Vite + React app that calls the API. It never talks to Gemini directly.

![The React interface: "quelles sont toutes les dates du calendrier ?" answered with a table; its 25 excerpts are grouped in one source card, and citation [6] has opened excerpt 6](docs/screenshot.png)

- Chat with answers rendered as Markdown, including tables (`react-markdown` + `remark-gfm`).
- Citations `[n]` are buttons: they open the card holding excerpt n and move the focus to that excerpt.
- Sources are grouped by document and page: one card "Calendrier universitaire 2026-2027 · page 1 ·
  25 extraits" instead of 25 identical cards. Opened, it lists the excerpts with their numbers; the context
  they share ("Calendrier de l'année universitaire 26-27") is shown once. Cards and citations show the
  document's `titre`; the file name is in the tooltip.
- **Arrêter** while an answer is being generated (`AbortController`), **Modifier** on the last question
  (puts it back in the input; sending replaces the last exchange), **Réessayer** after an error.
- Follow-ups: each request sends `previous`, the last question that got an answer.
- **Signaler une réponse fausse** under each answer, with an optional comment → `POST /feedback`.
- French error messages: 503 quota/busy (the API's own message), 429, 422, server unreachable.
- 5 example questions on the welcome screen, and a permanent notice: "Vérifiez l'information officielle
  auprès de l'administration en cas de doute. Ne saisissez pas de données personnelles."

Settings:

- **Colours**: CSS variables at the top of `frontend/src/styles.css` (`--primary: #8b1e3f` and its shades).
  Every text colour has a contrast of at least 6:1 with its background, and borders of interactive elements
  at least 3:1.
- **Logo**: `public/LOGO.jpg` at the project root (Vite's `publicDir` points to it, so there is only one copy).
- **API address**: the page calls relative paths (`/ask`). `npm run dev` (port 5173) forwards them to
  `API_PROXY_TARGET` (default `http://localhost:8000`); copy `frontend/.env.example` to `frontend/.env.local`
  to change it. `VITE_API_URL` is only for an API on another origin.

Checked on 2026-11-09 in headless Edge, with real Gemini answers. Desktop 1280 px and mobile 390 px:
suggestions, loading, citations (in text and in tables), source cards, Arrêter, Modifier, `previous` sent on
follow-ups, feedback, 503/429/network error messages (faked in the page), keyboard focus, no horizontal
scroll, no console error. These checks are not automated in the repository yet.

Production build: `npm run build` (output in `frontend/dist/`, not in git); `uvicorn api:app` then serves it.

## Deployment

**Ready for deployment, not deployed.** The planned host, Hugging Face Spaces, now requires a paid
subscription for Docker Spaces (November 2026), so nothing is online.

What is ready: a `Dockerfile` that builds the page, installs CPU-only torch, downloads the embedding model at
build time and runs uvicorn on port 7860 as a non-root user; a `.dockerignore`; and `deploy/prepare_space.py`,
which copies an allow-list of files (code, `chunks.json`, `embeddings.npy`) into `space_build/`, the build
folder. `chunks.json` and `embeddings.npy` never go to the public repository. The image was built and tested
locally on 2026-11-16.

Alternatives, step by step in [DEPLOY.md](DEPLOY.md) (French):

- **Local demo**: `npm run build` then `uvicorn api:app --port 8000`, or the Docker image on port 7860.
- **Temporary tunnel** (cloudflared, ngrok) to show the local app to someone; anyone with the link uses your
  Gemini key, so stop it right after.
- **Google Cloud Run**: deploy the same image with `--port 7860` (Cloud Run expects 8080 by default); the
  image stays private in your project.
- **Hugging Face Spaces** with a paid subscription: the original plan, still documented.

## Adding or archiving a document

`documents_status.json` says, for each file in `documents/`, how to show it and whether it is still in
force. It is edited by hand; no Python change is needed.

```json
"Plaquette_Dep_Informatique_2017.pdf": {
  "titre": "Plaquette du département Informatique (2017)",
  "status": "archive",
  "annee_scolaire": "2017",
  "note": "Describes 3rd-year specialities that no longer exist."
}
```

- `titre`: the name the student sees on source cards and citations, instead of the file name.
  Short and explicit: the kind of document, the programme, the year if it matters
  ("Calendrier universitaire 2026-2027", "Plan d'études Informatique", "Convention de stage PFE (anglais)").
  Optional: without it the file name is shown, and the API logs a warning at startup.
- `status`: `"actuel"` = used to answer. `"archive"` = left out of the search, **unless** the question asks
  about the past (`ancien`, `avant`, `archive`, `précédent`, `en 2017`...). When an archived excerpt is used,
  the answer says that it comes from an old document.

**Add a document:** copy the file into `documents/`, add an entry in `documents_status.json` with its
`titre` and `status` (copy an existing entry and keep the file name as the key, exactly), then run
`python chunk_documents.py` and `python embed_chunks.py`.
A file missing from `documents_status.json` is treated as `actuel` and a warning is printed.

**Archive a document** (for example when next year's calendar arrives): change its `status` to
`"archive"` and run `python chunk_documents.py`, then `python embed_chunks.py`.

**Rename a document for students:** change its `titre`, then restart the API. Nothing to re-run.

Restart the API (or the Streamlit app) after any change: everything is loaded once at startup.
The Streamlit app still shows file names.

## Evaluation results

Test set: 62 questions written by hand (`eval_questions.json`). For each question, the file and the text
that the right chunk must contain. Four types: `direct` (close to the document's wording), `paraphrase`,
`noisy` (abbreviations, no accents, fragments such as "forum entreprises date"), `crosslingual` (question and document in different languages).

- **hit@k**: the right chunk is among the first k results.
- **MRR**: average of 1/rank of the right chunk (1 = always first).

Latest run (2026-11-20, default semantic mode, with the "rentrée" synonym; retrieval only, the top 8 chunks go
to the LLM):

| Type | Questions | hit@1 | hit@3 | hit@5 | hit@8 | MRR |
|---|---|---|---|---|---|---|
| direct | 26 | 85% | 96% | 100% | 100% | 0.901 |
| paraphrase | 16 | 69% | 75% | 81% | 81% | 0.721 |
| noisy | 17 | 71% | 82% | 88% | 88% | 0.770 |
| crosslingual | 3 | 33% | 67% | 67% | 100% | 0.492 |
| **all** | **62** | **74%** | **85%** | **90%** | **92%** | **0.799** |

Every measured change is one line in [results.md](results.md) (`python evaluate.py "what changed"`).
Design choices and the alternatives considered are in [DECISIONS.md](DECISIONS.md).

The test set is small: one question is about 2 points, so these numbers show a trend, not a guarantee.

### Answer evaluation

`evaluate_answers.py` runs the whole pipeline (search, Gemini, retry after a refusal) on the 30 questions of
`eval_answers.json`: 25 with an answer in the documents (each expected fact quotes its chunk) and 5 that must be
refused (canteen menu, weather, salary, exam date of one course, weeks per course). Results of 2026-11-20 (branch
`answer-eval`; automatic, to be checked by hand):

| Mode | facts correct | expected source cited | correct refusals | wrong refusals | inventions | mean time | Gemini calls / question |
|---|---|---|---|---|---|---|---|
| semantic | 24/25 | 24/25 | 5/5 | 2/25 | 0/5 | 6.3 s | 1.43 |
| hybrid+rerank | 24/25 | 24/25 | 5/5 | 1/25 | 0/5 | 8.0 s | 1.30 |

Final numbers after fixing two bugs of the expectations (re-scored from the cache), skipping the reranker for
questions about the past, adding the "rentrée" synonym and re-running the touched questions; first run and
details in [results.md](results.md).

Answers and the excerpts given to Gemini are saved in `answer_runs/` (not in git: it contains document text);
`--report semantic hybrid+rerank --doubtful 10` lists the answers to read by hand. Cached answers are reused, so
a second report costs no API call.

### Search modes

`SEARCH_MODE` (environment variable) chooses how chunks are found. Measured on the same 62 questions
(branch `hybrid-search`, 2026-11-20); details, per-question rank changes and image sizes in
[results.md](results.md).

| Mode | hit@1 | hit@3 | hit@5 | hit@8 | MRR | mean search time |
|---|---|---|---|---|---|---|
| `semantic` (**default**) | 74% | 85% | 89% | 90% | 0.795 | 38 ms |
| `semantic` + "rentrée" synonym (branch `answer-eval`) | 74% | 85% | 90% | 92% | 0.799 | 39 ms |
| `hybrid`: embeddings + BM25, fused by Reciprocal Rank Fusion | 73% | 87% | 89% | 89% | 0.794 | 40 ms |
| `hybrid+rerank`: + cross-encoder on the 25 best | 85% | 92% | 94% | 94% | 0.882 | 2526 ms |

| Type | n | semantic MRR | hybrid MRR | hybrid+rerank MRR |
|---|---|---|---|---|
| direct | 26 | 0.901 | 0.886 | 0.974 |
| paraphrase | 16 | 0.708 | 0.740 | 0.865 |
| noisy | 17 | 0.770 | 0.755 | 0.796 |
| crosslingual | 3 | 0.492 | 0.500 | 0.667 |

- **`semantic` stays the default.** `hybrid` is no better on hit@5 (89% = 89%) and its MRR is within noise:
  it helps some reworded questions ("Si je ne viens pas à un examen..." rank 24 -> 2) and hurts others ("cmb
  d'absence max par semestre" 1 -> 19: BM25 matches exact words, "absence" is not "absences").
- **`hybrid+rerank` is clearly better** (MRR +0.087, hit@5 +5 points) **but costs about 2.5 to 3 s per question
  on a laptop CPU** (two runs: 2.5 s and 3.2 s), above the 1.5 s budget, and +465 MB in the Docker image
  (`--build-arg WITH_RERANKER=1`). Optional: `SEARCH_MODE=hybrid+rerank`. The reranker
  (`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`, multilingual, Apache-2.0, 471 MB) is downloaded on first use.
- Both new modes lose the 2017 brochure for "quelles étaient les anciennes options avant 2026" (strict xfail
  tests in `tests/test_hybrid.py`).

## Known limits

- **Answers can be wrong.** Always check the cited source.
- **Answers are scored automatically on 30 questions only** (`evaluate_answers.py`): facts present, source
  cited, refusal correct. The check is text matching; it misses correct answers worded differently, so the
  doubtful answers must be read by hand.
- **Paraphrases are the weak spot:** 4 of 16 reworded questions never get the right chunk in the top 8.
- **The retry after a refusal recovers only about half of the badly worded questions.** The model rewrites
  the question, the search runs again, the model answers again. On 2026-11-15 it recovered "PFE durée
  minimum" once out of two runs, and never "Le rapport de PFE  confidentiel ?" (the answer is in the English
  agreement, rank 26 for the rewritten question). A second refusal is kept, with "Essayez de reformuler votre
  question avec plus de détails (filière, année)."
- **A refusal costs 3 Gemini calls** (answer, rewrite, second answer) instead of 1, so refused questions use
  the free quota three times faster. Answered questions still cost 1 call.
- **The default search is purely semantic.** Keyword search (BM25) and a reranker exist as options
  (see Search modes), but BM25 alone does not help on the test set, and the reranker, which does, is too slow on
  a CPU to be the default. With the default, exact codes and rare words can be missed, and French questions about
  English documents rank them low.
- **The documents contradict each other on the PFE duration**: 15 weeks in the internship agreement ("minimum
  duration of the internship is 15 weeks") and in the student guide ("quinze (15) semaines réservées à la
  réalisation du projet de fin d'études"), "Minimum 16 semaines" in the study plans. The assistant can give
  either; only the administration can say which is right.
- **"List everything" questions are partial.** They get 25 chunks, but the calendar alone has 50 lines:
  "toutes les dates du calendrier" returns part of them, with a warning that the list may be incomplete.
- **Vocabulary mismatch is fixed by hand, word by word.** Students say "options", the Informatique study
  plan says "panier d'option" / "matières optionnelles": `SYNONYMS` in `build_prompt.py` adds the documents'
  words to the search and tells the model about them. Other student words may still miss.
  "Les options en 3ème année informatique" now gets an answer, but the list of courses is partial
  (13 of the 28 basket courses reach the model), and the model may expand "SI / Rx / Emb" from its own
  knowledge.
- **The typo fixer only knows the documents' words and a hand-made list** (`french_words.txt`). A correct
  French word that is in neither list and is one letter away from a document word can still be "fixed":
  add it to `french_words.txt`. Tested on 40 normal questions (`tests/test_correct.py`).
- **Gemini answer time varies a lot** (0.6 to 18 s for a trivial prompt on 2026-11-09). Each model gets
  30 s (`ask.TIMEOUT_MS`), then the next one is tried. The faster model is first, a "lite" one: its
  answers are not evaluated yet.
- **API rate limit is in memory, per process:** it resets on restart and is not shared between several
  uvicorn workers or containers. Behind a proxy it needs `uvicorn --proxy-headers` (set in the `Dockerfile`),
  otherwise every visitor has the proxy's IP.
- **Archive detection is a word list.** A question about the past without one of those words won't see
  archived documents; a current question containing "avant" will.
- **No OCR:** scanned PDFs are not read.
- **Short memory:** the chat only remembers the previous question, and the React page keeps nothing
  after a reload.
- **Arrêter only stops the waiting.** The server finishes its Gemini call anyway, so a stopped question
  still uses the free quota.
- **Free Gemini tier:** rate limits. The app tries several models in turn and shows a clear message
  when all are busy.
- **Parsers depend on file names and layouts** (`PE_`, `Calendrier`, `Guide_`). A new layout may need
  changes in `table_chunks.py` or `article_chunks.py`.

## Files

```
app.py                 Streamlit chat interface (older; the React one replaces it)
frontend/              React interface (Vite): src/App.jsx, src/components/, src/styles.css, src/api.js
api.py                 FastAPI: /ask, /health, /feedback (CORS, rate limit, error mapping)
graph.py               the pipeline as a LangGraph graph (used by api.py unless USE_LANGGRAPH=0)
kg/load_graph.py       chunks.json -> Neo4j knowledge graph (courses, UEs, semesters, programs, passages)
mcp_server/server.py   MCP server: list_courses, get_course_info, get_ue, search_documents
agent/                 graph_agent.py (LangGraph agent), llm.py (Gemini, rate limit, retries), grounding.py
eval/                  compare_configs.py (3 configurations), make_graph_questions.py, graph_questions.json,
                       RESULTS.md, results.json
docs/                  make_graph_images.py draws graph.png and graph_schema.png from Neo4j (networkx, matplotlib)
docker-compose.yml     neo4j + kg-loader + api: everything with one command
TODO.md                planned fix of the Mécatronique UE 3.6* extraction
pytest.ini             tests are in tests/ (test_tables.py at the root is a manual script)
tests/                 pytest: API (Gemini faked), model fallback, typo fixer, synonyms, hybrid search
ask.py                 retrieval + Gemini call, model fallback, CLI entry point
build_prompt.py        query clean-up, retrieval, enumeration/archive detection, prompt rules
followup.py            merges the previous question for follow-ups ("et en 2ème année ?")
suggestions.py         question suggestions shown while the student types
config.py              reads .env
french_words.txt       everyday words the typo fixer must never change (edited by hand)

chunk_documents.py     documents/ -> chunks.json (uses documents_status.json)
table_chunks.py        study-plan tables (+ their footnotes) and calendar parsers (pdfplumber)
article_chunks.py      student guide: one chunk per article
embed_chunks.py        chunks.json -> embeddings.npy
documents_status.json  actuel / archive for each document (edited by hand)

evaluate.py            hit@k and MRR on eval_questions.json, appends to results.md
evaluate_answers.py    answers of the full pipeline on eval_answers.json (real Gemini calls, cached)
eval_answers.json      30 questions with expected facts, source and refusal, each fact quoting its chunk
eval_questions.json    62 hand-written test questions
add_question.py        helper to add a test question
results.md             history of every measured change
DECISIONS.md           design choices, alternatives, known weaknesses

debug_question.py      rank of the expected chunk for one eval question (same search as evaluate.py)
why.py                 what the real search returns for a question (typo fixes, synonyms, archives)
find_chunk.py, show_source.py, list_semesters.py, check_years.py
                       inspect chunks.json (by word, by document, study-plan semesters)
test_tables.py, check_documents.py
                       inspect the PDFs (tables of one page; pages and characters per document)

.streamlit/config.toml interface theme
public/LOGO.jpg        logo shown in both interfaces
Dockerfile             container image (page + API, port 7860); ready, not deployed
.dockerignore          never in the image: documents, .env, .venv, node_modules, feedback.jsonl
requirements-deploy.txt  Python dependencies of the image (no Streamlit, no test tools)
deploy/                prepare_space.py (allow-list copy to space_build/, the build folder),
                       space_README.md (settings file, only for a Hugging Face Space)
DEPLOY.md              deployment options and steps (French)
docs/WALKTHROUGH.md    module-by-module walkthrough for interviews (French)
INTERVIEW_QA.md        interview questions (being merged into docs/WALKTHROUGH.md)
docs/demo.gif          20 s demo at the top of this README
docs/screenshot.png    screenshot of grouped sources
.env.example           template for .env (the real .env is never committed)

Not in git: documents/, chunks.json, embeddings.npy, feedback.jsonl, answer_runs/, .env, .venv/,
            frontend/node_modules/, frontend/dist/, space_build/
```

## Stack

Python 3.10, pypdf, pdfplumber, python-docx, sentence-transformers (`intfloat/multilingual-e5-small`),
NumPy, rank_bm25 (optional hybrid search), Google Gemini API, FastAPI + uvicorn, pytest,
React 19 + Vite (react-markdown, remark-gfm),
Streamlit. GraphRAG agent: Neo4j 5.26 Community (Docker) + neo4j Python driver 6.4, official MCP Python SDK
(`mcp` 2.3), LangGraph 1.2, Gemini function calling (google-genai), Docker Compose.

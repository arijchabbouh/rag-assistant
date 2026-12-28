# Decisions

One entry per design choice: what, why, what else was possible.

## Evaluation (2026-10-05)

**Metrics: hit@k and MRR, on retrieval only.**
hit@k says whether the right chunk reaches the LLM; MRR says how high it is ranked.
Alternatives: precision@k (needs every relevant chunk labelled, too costly by hand), nDCG (useful with
graded relevance; here a chunk is right or wrong), RAGAS (judges the written answer with an LLM: slower,
costs API calls, less reproducible). Chosen because they are free, deterministic, and run in seconds.

**Ground truth = file name + keywords that the right chunk must contain**, not chunk ids.
Chunk ids change every time the chunking changes; keywords survive a re-chunking.
Cost: a keyword that is too general accepts wrong chunks, so each keyword must be specific.
`evaluate.py` prints BAD KEYWORDS when no chunk can match.

**Questions are tagged by type** (direct, paraphrase, noisy, crosslingual).
The first 26 questions were close to the documents' wording and scored 100% hit@8: a test that everything
passes cannot show an improvement. The per-type table shows where retrieval is weak (paraphrases: 75% hit@8).

**The system never reads the eval set.**
`build_prompt.py` used to add the words of `eval_questions.json` to the typo-fix vocabulary, so eval
questions were never "corrected" while real questions were. Removed. Measured effect: MRR 0.802 → 0.796.

**Every measured change is one line in `results.md`** (`python evaluate.py "what changed"`).

## Calendar parsing fix (2026-10-09)

The month regex in `table_chunks.py` accepted "févr" and "avr" but the calendar writes "fev" and "avril",
so 6 calendar lines were silently dropped (492 → 498 chunks). Found by comparing the raw PDF text with
`chunks.json`, not by the eval: no question asked about those lines. Scores unchanged (MRR 0.796).
Lesson: the eval only measures what its questions cover; a parser also needs a "nothing was lost" check.

## Answer formatting (2026-10-09)

**The prompt asks for a Markdown table when the answer is a list of dates or a list of courses with several
attributes**, and for a plain sentence when the answer is one fact.
Alternative: build the table in Python from the retrieved chunks. Rejected for now: it needs structured
fields (date, event, coefficient...) and the chunks are plain sentences. Cost of the prompt approach: the
format is not guaranteed, the model decides.

## "List them all" questions (2026-10-09)

**A question detected as an enumeration ("toutes les dates", "liste des matières") gets 25 chunks instead of 8.**
Detection is a regex: an exhaustive wording followed by a generic plural noun. Normal questions keep 8,
because extra chunks are noise for a single-fact question.
Alternatives: always send 25 (worse answers on normal questions, more tokens); ask an LLM to classify the
question (one more API call per question); answer list questions from the structured data without retrieval
(the right long-term fix, needs structured chunks). The regex is cheap and its failure is safe: a missed
enumeration still gets rule 8 of the prompt, which adds "cette liste peut être incomplète".
Limit: the calendar has 50 lines, so even 25 chunks give a partial list.

## Document status: current vs archived (2026-10-09)

**`documents_status.json` marks each document "actuel" or "archive"; archived chunks are left out of the
search unless the question asks about the past** ("ancien", "avant", "archive", "précédent", "en 2017").
Why: the 2017 brochure describes three third-year specialities that the current study plan replaced with
a common core and three baskets of optional courses. Both were retrieved together and the model could
answer with the 2017 structure.
Why a JSON file and not the code: a non-developer can change a status without touching Python.
Alternatives: delete old documents (loses the ability to answer "how was it before"); let the LLM decide
from dates in the text (unreliable, most chunks carry no date); rank newer documents higher (a soft
preference still lets an old answer through).
In the eval, the 2 questions whose answer is in the brochure are searched with archives included.

## Typo fixer: never rewrite correct French (2026-11-09)

The old `correct()` "fixed" any word absent from the documents into the closest document word: on the
52 eval questions it changed 24 ("Quel" → "Que", "faut" → "fait", "menu" → "ment", "anciennes" → "antennes",
"noté" → "note"). A word is now left alone if it is:
1. a document word, or in `french_words.txt` (everyday words, edited by hand);
2. typed with accents: accents are only added to accent-less words ("delai" → "délai"), never changed;
3. another form of the candidate (same stem, plural/feminine/conjugation ending: "visitent" / "visites",
   "accordée" / "accorder").
Alternatives: only fix words of 5+ letters (would block "foum" → "forum" and still allow
"change" → "charge"); a full French dictionary (a large dependency or file for a small benefit).
`tests/test_correct.py`: 40 normal questions must come out unchanged, 13 real typos must be fixed.
Eval: hit@1 73% → 75%, MRR 0.796 → 0.804, hit@8 unchanged, noisy unchanged. hit@5 92% → 90%: "Le rapport
de PFE peut-il être confidentiel ?" goes from rank 5 to 7, because the old rule turned the French word
"confidentiel" into the English "confidential", which matched the English agreement by accident. Still in
the top 8 sent to the LLM. Not restored: translating is not a typo fix.
Lost on purpose: "infotronique" → "infotroniques" (singular/plural, left to the search model).

## "Options" → "panier d'option" (2026-11-09)

"Quelles sont les options en 3ème année informatique ?" was refused: the Informatique study plan never says
"option". Its footnote (page 6): « Les élèves ingénieurs admis en troisième année sont invités à choisir
6 matières optionnelles à raison des deux matières de chaque panier d'option » ; the tables say
"ISI6.Panier SI", "ISI7.Panier Rx", "ISI8.Panier Emb". Three changes, each needed:
1. **Footnotes are indexed** (`table_chunks.py`): lines starting with "*" under or inside a study-plan table
   become chunks, with the same context header as the courses. +5 chunks (Informatique, Mécatronique,
   3× GSIL), none removed. Before, no chunk said what a "panier" is.
2. **`SYNONYMS` in `build_prompt.py`**: "option(s)" adds "panier d'option, matières optionnelles" to the
   search (basket chunks in the top 25: 4 → 13; the footnote is rank 1). Not for questions about the past
   ("les anciennes options" means the 2017 brochure's specialities: with the synonyms it lost the brochure).
3. **The prompt shows the same words to the model** ("Vocabulaire des documents pour cette question : ...").
   With the right excerpts but without this line, gemini-3.1-flash-lite refused 2 times out of 2 (once while
   quoting the right sentence); with it, it answered 2 times out of 2.
Alternative: a glossary in the prompt rules for every question (more tokens on every question, for one word).
Eval unchanged (no eval question is about Informatique options): kept as `tests/test_synonyms.py`.

## One more try after a refusal (2026-11-15)

10 fragmentary questions were added to the eval (type `noisy`, 62 questions): "forum entreprises date",
"coef regulation meca", "PFE durée minimum"... Each checked with `add_question.py` (one matching chunk).
Diagnosis, end to end with Gemini: 8 answered; the 2 refusals were search failures (right chunk at rank 18,
and outside the top 25), not the model refusing a good excerpt.
**Fix:** when the answer is the refusal sentence, the model rewrites the question as a clear, self-contained
one (temperature 0, the student's acronyms kept, nothing added), the search runs again on it and the model
answers again, once. A second refusal is kept, followed by "Essayez de reformuler votre question avec plus de
détails (filière, année)." Answered questions cost nothing more; refused ones cost two more calls (rewrite +
answer), not one.
Checked on real runs: "quel est le menu de la cantine" and "combien de semaines dure chaque matière" stay
refused; good questions are answered in one call. Recovered: "PFE durée minimum" in 1 run out of 2 (the
model sometimes refuses the guide's "quinze semaines réservées au PFE", which does not say "minimum"; the
documents also disagree: 15 weeks in the agreement and the guide, "Minimum 16 semaines" in the study plans).
Not recovered: "Le rapport de PFE  confidentiel ?" → "Le rapport de PFE est-il confidentiel ?", whose answer
(in the English agreement) is at rank 26; "peut-il être confidentiel" would be rank 7. Not tuned further:
fitting the rewrite prompt to two eval questions would be tuning on the test.
Rewrite prompt lessons: without constraints it added assumptions ("les modalités pour rendre le rapport
confidentiel") and the school's name; spelling out "PFE" lost the English chunk (the search expands acronyms
itself), so acronyms written by the student are kept.
Alternatives: always rewrite before searching (one more call on every question, and it can damage good
questions); a reranker (new model to run).
evaluate.py is unchanged by this (it measures retrieval only): 74% / 85% / 89% / 90%, MRR 0.795.

## Sources grouped by document and page (2026-11-15)

"Quelles sont toutes les dates du calendrier ?" cites 25 calendar lines: the interface showed 25 identical
cards "Calendrier universitaire 2026-2027, page 1", and the answer's table had a "Source" column repeating
the same document. Now:
- the React interface groups the cited excerpts by document and page (`frontend/src/groupSources.js`); a
  card lists its excerpts with their numbers, so a citation [n] opens the right card and focuses excerpt n;
  the " — " context shared by all excerpts of a card is shown once;
- RULES (rule 7): a "Source" column only when the rows come from several documents; otherwise the citation
  goes at the end of each row's last cell. Without an example the model still added the column in 1 table
  out of 4; with the example in the rule, 0 out of 6. With several documents it chose to keep the citations
  in the cells (the "Filière" column already tells the rows apart): allowed by the rule.
Alternative: deduplicate in the API (would change the [n] numbering that the answer text relies on).

## GraphRAG agent: knowledge graph (2026-12-28)

**The graph is parsed from chunks.json, not from the PDFs.** One extraction, so the graph and the RAG cannot
disagree, and the graph's passage ids are the retriever's chunk ids. Alternative rejected: return structured records
from `study_plan_chunks()` (touches the extraction, risk of changing the RAG). Guard: a test checks that 341 of 341
course chunks parse.

**Folder `kg/`, not `graph/`.** A `graph/` package would shadow `graph.py` (the LangGraph pipeline): Python imports a
package before a module of the same name, and `import graph` in `api.py` would break.

**One Matiere node per (program, semester, UE, name); one UE per (program, semester, code).** The same course name
has different hours or credits in different programs. Cross-program lookup uses the indexed `nom` property.
Alternative rejected: one shared Matiere node (it would hold conflicting facts).

**Options and paniers are `Option` nodes between Semestre and UE** (`type` = "option" for GSIL, "panier" for
Informatique, read from the UE code "UE* ISI6.Panier SI").

**Two versions of GS Infotroniques semester 5** (PDF pages 5 and 6, "appliqué pour AU 24-25" / "AU 25-26"): the chunk
text does not say which, the page does. A 2-line mapping in `kg/load_graph.py` quotes the PDF headings; one Semestre
node per version (`applique_pour`). Alternative rejected: keep only the latest (loses data the PDF still contains).

**Mécatronique UE 3.6\*: code only, no name.** The extraction gives all 8 courses the name of the first of 4
optional sub-units (wrong for 6 of them, also in the RAG). Fix planned in `TODO.md`, as a separate commit with the
retrieval evaluation before and after.

**Blank cells stay absent (null), never 0; credits and coefficient stay one property** (one column in the PDFs).
Footnote marks in hour cells ("90*") are dropped from the number; the passage text keeps them.

**Idempotent loading:** `MERGE` on `id` plus a uniqueness constraint per label; `SET n += props` removes a property
whose new value is null. `--reset` wipes the database for a clean reload.

## GraphRAG agent: MCP server (2026-12-28)

**Official `mcp` SDK 2.3 (`MCPServer`), stdio transport.** The agent starts the server as a subprocess. Alternative
rejected: Streamable HTTP as a separate service (one more container and port for one client). Cost: the subprocess
loads the embedding model a second time in the API container (memory).

**Errors are returned as `{"error": ...}` with the valid choices** (programs, semesters, options, close course
names), not raised: the LLM reads the message and can correct its call.

**Course lookup by name in 4 steps:** exact name (uses the `Matiere.nom` index), same name without accents/case,
names containing the text, otherwise up to 5 close names (difflib). At most 10 matches are returned.

**Program matching by words:** every meaningful word of the input must start a word of the program's name or id
("génie informatique" → informatique, "logistique" → gsil); "info" is ambiguous and gives the two candidates.

**`search_documents` imports `build_prompt` on first call** with stdout redirected to stderr: in stdio transport,
stdout carries the MCP messages, a stray print would break the protocol.

**The xfailed test** (`tests/test_hybrid.py`, "brochure at rank 10 in hybrid mode") predates this work and is about
the hybrid retrieval mode; it is not related to the graph.

**Network note:** on 2026-12-28 huggingface.co reset connections; `SentenceTransformer` checks the hub on load, so
the retriever failed to import. `HF_HUB_OFFLINE=1` (already set in the Dockerfile) reads the cached model; the tests
of this work were run with it.

## GraphRAG agent: the agent loop (2026-12-28)

**Gemini's native function calling with google-genai, no LangChain wrapper.** The tool declarations are built from
the MCP server's own `list_tools` (name, description, JSON schema), so the agent knows only what the server announces.
Alternative rejected: `langchain-google-genai` + `langchain-mcp-adapters` (two more dependencies and layers to
explain for the same loop).

**LangGraph loop: call_model -> run_tools -> call_model ... -> check.** At most 6 tool calls per question; after
that the model is called without tools, so it must answer. A tool outside the configuration gets an error result
and the server is not called.

**The model's message is appended to the conversation as Gemini returned it** (not rebuilt from text), so the
thought signatures of Gemini 3 models stay valid across turns.

**Own Gemini wrapper for the agent (`agent/llm.py`), the RAG's `ask.generate` untouched.** The agent needs async
calls, tool declarations and token counts; changing `ask.generate` would change the RAG. Same model list as
`ask.MODELS`, written again because importing `ask` loads the embedding model. Rate limiter: one request every 4 s
per process (`GEMINI_MIN_INTERVAL`, free tier about 15 per minute); on 429/5xx/timeout the next model is tried,
then all models again after 5, 10, 20 s. temperature=0 for repeatable runs. Each call is logged with its model,
input/output tokens (output includes thinking tokens) and seconds.

**Refusal sentence of the agent: "Je ne trouve pas cette information dans les documents officiels."** It starts
like the RAG's refusal, so `evaluate_answers.is_refusal` recognises both. An empty model answer becomes the refusal.

**The MCP server runs as a stdio subprocess of the agent, one per agent process.** It receives only the variables
it needs (NEO4J_*, HF_*, SEARCH_MODE): by default the SDK starts it with a minimal environment.

## GraphRAG agent: grounding check (2026-12-28)

**What is checked:** every `[node:id]` exists in Neo4j; every `[passage:id]` was returned by a tool in this
conversation (the model cannot cite a passage it never saw); every number of hours ("45 h") or credits/coefficient
("3 crédits", "coefficient : 6") in a sentence is a value of a source cited in that sentence (or on its line): hours
and credits of a cited course, coefficient of a cited UE, any number of a cited passage's text; and an answer that is
not the refusal cites at least one source. Alternative rejected: an LLM judge of faithfulness (one more paid call per
answer, not deterministic, harder to test).

**A node only has to exist in the graph, not to have been returned by a tool.** Node ids are long and specific
(`informatique/s2/ue-tc-8/...`); an id that exists is almost certainly copied from a tool result, and the number check
still ties each number to that node's real values. A passage, whose id is a bare number, must have been returned.

**Numbers without a unit are not checked** (table cells, "8 matières"): their meaning is unknown, so a check would be
a guess. Sums are not supported: "135 h for the semester" is not a property of any node and fails the check.
Known limit, listed in the README.

**On failure: one retry with the failures as feedback, then the refusal.** The feedback names each bad citation or
number, so the model can fix it. A second failure returns "Je ne trouve pas cette information dans les documents
officiels." rather than an answer with an unverified fact.

**Neo4j unreachable during the check = failure** (the answer cannot be verified, so it is not returned as verified).

**Failures are logged** with the `agent.grounding` logger and as one JSON line each in `logs/grounding_failures.jsonl`
(not in git: answers contain the students' questions).

## GraphRAG agent: evaluation (2026-12-28)

**Questions: the 30 of `eval_answers.json` + 20 graph questions; the 62 of `eval_questions.json` stay for retrieval
metrics** (they have no expected answers).

**Graph questions are generated from the graph** (`eval/make_graph_questions.py`): each question is stored with the
Cypher query that computes its expected answer, and a test checks that the stored answers still equal what the
queries return. The question wording was written by Claude and must be reviewed. Mix: 4 semester lists, 4 single
values (hours, credits), 4 counts, 3 option/panier lists, 5 trick questions (semester 7, courses, an option and a
program that do not exist; checked absent from `chunks.json`: "Aéronautique" was rejected because the 2017 brochure
mentions it).

**Correctness by text matching, no LLM judge.** Existing questions: `evaluate_answers.score` (all expected facts
present; refusal when required), the grading already used for the RAG. Graph questions: list = every expected name
present and no course of another semester/option of the same program (a distractor contained in an expected name is
ignored); value/count = the expected number written in the answer (digits inside citations ignored); trick = refusal.
Alternative rejected: LLM-as-judge (cost, non-deterministic, would need its own validation). Limit: a correct answer
worded differently (an abbreviated course name, "huit" instead of 8) counts as wrong.

**rag_only grounding:** its `[n]` citations are rewritten as `[passage:<chunk id>]` and checked by the same checker
(id = a retrieved passage, numbers = in the cited passage's text), so the three configurations share one metric.

**graph_only computes the grounding check but does not enforce it**, to measure how often an unchecked agent cites
something wrong; graph_rag enforces it.

**Costs measured, not estimated:** tokens from Gemini's `usage_metadata` (input + output + thinking) of every call of
an answer; for rag_only by wrapping `ask.client.models.generate_content` in the evaluation script only. Latency =
wall time of the whole answer. The MCP server is warmed up (one search, not timed) before the agent runs, because
rag_only loads its embedding model before timing starts.

**Cache:** `answer_runs/compare/<config>.json`, keyed by question (config in the file name): a rerun only asks what is
missing; `--report` recomputes the scores without any call. Not in git (answers contain document text).

## GraphRAG agent: packaging (2026-12-28)

**One image for the API and the graph loader; the MCP server runs inside the API container** as the agent's stdio
subprocess. `docker compose up --build` starts neo4j, then `kg-loader` (loads the graph once and exits), then `api`
(waits for both). Alternative rejected: a separate MCP container over HTTP (more moving parts for one client).

**The agent starts on the first `/agent/ask` call, not at API startup**, so `/ask` and its tests never pay for the
subprocess. A dedicated asyncio task opens and closes the MCP client (anyio refuses to close a context from another
task).

**Build not verified on 2026-12-28 (first attempts; it passed later the same day, see "archive filter fix"):** `npm ci` (ECONNRESET), then `pip install` (read timeout), and huggingface.co
timed out all day (the Dockerfile downloads the embedding model at build time). The compose file validates
(`docker compose config`), the neo4j service runs, and `/agent/ask` was tested live with uvicorn. Not worked around
(e.g. copying the local model cache into the image), to keep the deployed image as it was designed.

**`/agent/ask` returns answer, citations, grounding status (verified / failed_then_refused / not_checked), latency,
tokens, Gemini calls and tool calls.** `/ask` is unchanged (its tests pass unchanged).

## GraphRAG agent: archive filter fix (2026-12-28, after the first evaluation)

**Diagnosis, corrected.** The first evaluation blamed both archive refusals on the archive filter. Checked one by one:
- "En 2017, quelles entreprises..." : real filter bug. The agent's query "... stagiaires ... 2017" lost the "en 2017"
  that `build_prompt.wants_archive` looks for, so the 2017 brochure was never searched.
- "quelles étaient les anciennes options avant 2026" : the agent's query does trigger the filter; the brochure was
  just not in its top 5. The RAG finds it at rank 8 with the student's words and k = 8.

**The agent passes the student's original question to `search_documents` (`student_question`), hidden from the
model.** The tool uses it for the archive filter (archive if the student's question OR the query asks about the past)
and for k, chosen like the RAG (`top_k_for`: 8, or 25 for "all the..."), so `MAX_K` goes from 20 to 25. The argument
is filled by `run_tools` from the state, not by Gemini: the model could forget it or reword it too.
Alternative rejected: asking the model in the prompt to keep the date words in its query (not enforceable).
Regression tests: `test_search_documents_archive_filter_reads_the_students_question`,
`test_search_documents_default_k_follows_the_rag`, `test_search_documents_gets_the_students_question_hidden_from_the_model`.

**UE coefficient vs course coefficient: fixed in the data the model sees, plus one prompt rule.** `get_ue` returned the
UE's coefficient under the key `coefficient`, next to each course's `credits_coefficient`; the model gave the UE value
(5, 7) for two course questions. The key is now `coefficient_ue`, the tool docstrings say which is which, and rule 5
of the system prompt says a course's coefficient is its `credits_coefficient`. The grounding check cannot catch this
(the number is a real property of a cited node). Alternative rejected: removing the UE coefficient (it is real data
and answers "quel est le coefficient de l'UE ...").

**`run_query` reports "graph unavailable" only for connection and authentication errors** (`ServiceUnavailable`,
`SessionExpired`, `AuthError`). Before, any neo4j error, including a Cypher mistake, became "Neo4j n'est pas
joignable", which hid bugs. Changed after the rerun had started; it only affects error paths, and no tool error
occurred in the rerun.

**Rerun:** `python -m eval.compare_configs --configs graph_only graph_rag --refresh`; rag_only reused from its cache
(its code did not change). The report now prints when the answers were produced. Result for graph_rag: 88% → 90%
overall, 80% → 87% on the existing questions, but 100% → 95% on the graph questions and 3 206 → 3 637 tokens per
answer. Fixed: the 2017 question, both coefficient questions, the PFE confidentiality question. New errors: forum and
rentrée (the model added "ENICarthage" to its query; the 8 passages became regulation articles), GSIL options
(answered from the regulation's wording instead of the graph's). The first run's results: `eval/results_before_fix.json`.

**Tried and not shipped: also retrieving with the student's words and merging the passages.** It targets 3 of the 4
remaining existing-question errors. The rerun stopped after 15 questions on the daily free-tier quota (429
RESOURCE_EXHAUSTED): the forum question was answered, the rentrée question still refused. 15 questions are not a
measurement, and every published number must match the committed code, so the change was reverted and the published
numbers are those of the complete rerun above. Next step when the quota allows: apply it and rerun graph_rag.

**Docker: the build passed on 2026-12-28 at the first retry** (npm, pip and the Hugging Face download all worked), and
`docker compose up --build -d` ran: kg-loader loaded the graph and exited 0, `/health` answered, `/agent/ask` reached
Gemini (which answered 429: the day's free quota was used by the evaluation). So the Dockerfile was not changed: no retries/timeouts or mounted model cache were added for a failure that did not
happen. If the network fails again, the first things to add are `PIP_DEFAULT_TIMEOUT`/`--retries` for pip,
`npm config set fetch-retries` for npm, and a build argument to skip the model download and mount the host's
Hugging Face cache read-only with `HF_HUB_OFFLINE=1`.

## Known weaknesses, not fixed yet

- A "list everything" question sees 25 chunks: "quelles sont toutes les dates du calendrier" returns 25
  dates out of 50, with the warning that the list may be incomplete. Still partial.

- No unanswerable questions in the eval set: refusals are a generation behaviour, and generation is not
  evaluated yet.
- 52 questions: one question is about 2 points. Differences below ~4 points are noise.

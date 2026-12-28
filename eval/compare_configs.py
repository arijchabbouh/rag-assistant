"""Compare 3 configurations on the same questions, with real Gemini calls (answers cached for cheap reruns).

    rag_only    the existing pipeline (graph.py: retrieve -> Gemini -> one retry after a refusal), unchanged
    graph_only  the agent with the 3 graph tools; the grounding check is computed but not enforced
    graph_rag   the agent with the 4 tools (graph + search_documents) and the grounding check enforced

Questions: the 30 of eval_answers.json (expected facts, 5 to refuse) and the 20 of eval/graph_questions.json
(expected answers computed by Cypher, 5 trick questions).

Metrics per configuration:
    correctness     existing questions: evaluate_answers.score (all expected facts in the answer, or the refusal when
                    the question must be refused); graph questions: every expected name/number in the answer and no
                    distractor (list), the refusal (trick)
    grounding rate  verified checks / all checks of agent/grounding.py (cited ids and numbers), non-refused answers;
                    for rag_only the [n] citations are mapped to their passages first
    refusal         % of the 10 questions to refuse that were refused
    false refusals  % of the 40 answerable questions that were refused
    latency, tokens average per answer (tokens = input + output, thinking included, every Gemini call of the answer)

usage:
    python -m eval.compare_configs                     run what is not cached yet, then write the reports
    python -m eval.compare_configs --configs graph_rag --only "UE TC.10"
    python -m eval.compare_configs --report            reports from the cache only, no API call
    python -m eval.compare_configs --refresh           ask again even if cached

Cache: answer_runs/compare/<config>.json, keyed by question (answer_runs/ is not in git: it holds document text).
"""
import argparse
import asyncio
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from evaluate_answers import is_refusal, normalize
from evaluate_answers import score as score_existing

ROOT = Path(__file__).resolve().parent.parent
CONFIGS = ("rag_only", "graph_only", "graph_rag")
EXISTING_FILE = ROOT / "eval_answers.json"
GRAPH_FILE = ROOT / "eval" / "graph_questions.json"
CACHE_DIR = ROOT / "answer_runs" / "compare"
RESULTS_JSON = ROOT / "eval" / "results.json"
RESULTS_MD = ROOT / "eval" / "RESULTS.md"
RAG_PAUSE = 4.0          # seconds after each rag_only question (its Gemini code has no rate limiter)


# ------------------------------------------------------------------- questions

def load_questions():
    """The 50 questions as dicts with "id", "set" ("existing" / "graph"), "question", "refuse" (bool)."""
    items = []
    for i, q in enumerate(json.loads(EXISTING_FILE.read_text(encoding="utf-8"))):
        items.append({**q, "id": f"existing-{i}", "set": "existing", "refuse": q["should_refuse"]})
    for q in json.loads(GRAPH_FILE.read_text(encoding="utf-8"))["questions"]:
        items.append({**q, "set": "graph", "refuse": q["kind"] == "refusal"})
    return items


# ------------------------------------------------------------------- scoring (no API, no Neo4j)

CITATIONS = re.compile(r"\[[^\]]*\]")


def answer_numbers(answer):
    """Numbers written in the answer, citations removed ([node:.../ue-2-1/...], [passage:338], [3] hold digits)."""
    text = CITATIONS.sub(" ", answer)
    return {float(n.replace(",", ".")) for n in re.findall(r"(?<![\w.,])(\d+(?:[.,]\d+)?)(?![\w])", text)}


def score_graph(item, answer):
    """{"correct": bool, "refused": bool, "recall": share of expected names found (list questions only)}."""
    refused = is_refusal(answer)
    if item["kind"] == "refusal":
        return {"correct": refused, "refused": refused, "recall": None}
    if refused:
        return {"correct": False, "refused": True, "recall": 0.0 if item["kind"] == "list" else None}
    text = normalize(CITATIONS.sub(" ", answer))
    if item["kind"] == "list":
        expected = [normalize(e) for e in item["expected"]]
        found = [e in text for e in expected]
        # a distractor contained in an expected name ("Analyse numérique" in "Analyse numérique 1") cannot be told apart
        distractors = [d for d in map(normalize, item.get("distractors", [])) if not any(d in e for e in expected)]
        extra = [d for d in distractors if re.search(rf"(?<!\w){re.escape(d)}(?!\w)", text)]
        return {"correct": all(found) and not extra, "refused": False, "recall": sum(found) / len(found),
                "extra": extra}
    return {"correct": all(float(e) in answer_numbers(answer) for e in item["expected"]), "refused": False,
            "recall": None}


def cited_files(record, chunk_sources, filiere_documents):
    """The document files an answer cites: passage -> its chunk's file; node -> the study plan of its program."""
    files = []
    for c in record.get("citations", []):
        if c["type"] == "passage" and isinstance(c["id"], int) and 0 <= c["id"] < len(chunk_sources):
            files.append(chunk_sources[c["id"]])
        elif c["type"] == "node":
            files.append(filiere_documents.get(str(c["id"]).split("/")[0], ""))
    return files


def score(item, record, chunk_sources, filiere_documents):
    if item["set"] == "graph":
        return score_graph(item, record["answer"])
    if record.get("sources") is None:      # agent answers: the files come from the citations
        record = {**record, "sources": [{"source": f} for f in cited_files(record, chunk_sources, filiere_documents)]}
    s = score_existing(item, record)
    correct = s["refusal_ok"] if item["should_refuse"] else bool(s["facts_ok"]) and not s["refused"]
    return {"correct": correct, "refused": s["refused"], "recall": None}


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def summarize(items, caches, chunk_sources, filiere_documents):
    """{config: metrics} from the cached answers."""
    summary = {}
    for config in CONFIGS:
        cache = caches.get(config, {})
        done = [(i, cache[i["question"]]) for i in items if i["question"] in cache]
        scored = [(i, r, score(i, r, chunk_sources, filiere_documents)) for i, r in done]
        grounded = [r["grounding"] for _, r, s in scored if not s["refused"] and r.get("grounding")]
        verified, total = sum(g["verified"] for g in grounded), sum(g["total"] for g in grounded)

        def rate(rows):
            return mean([1.0 if s["correct"] else 0.0 for _, _, s in rows])

        summary[config] = {
            "answered": len(done), "questions": len(items),
            "correct_all": rate(scored),
            "correct_existing": rate([x for x in scored if x[0]["set"] == "existing"]),
            "correct_graph": rate([x for x in scored if x[0]["set"] == "graph"]),
            "list_recall": mean([s["recall"] for i, _, s in scored if i["set"] == "graph" and i["kind"] == "list"]),
            "grounding_rate": verified / total if total else None, "grounding_checks": total,
            "fully_grounded_answers": mean([1.0 if g["ok"] else 0.0 for g in grounded]),
            "refusal_correct": mean([1.0 if s["refused"] else 0.0 for i, _, s in scored if i["refuse"]]),
            "false_refusals": mean([1.0 if s["refused"] else 0.0 for i, _, s in scored if not i["refuse"]]),
            "avg_seconds": mean([r["seconds"] for _, r in done]),
            "avg_tokens": mean([r["input_tokens"] + r["output_tokens"] for _, r in done]),
            "avg_llm_calls": mean([r["llm_calls"] for _, r in done]),
            "retries": sum(1 for _, r in done if r.get("retried")),
            "answers_from": min((r["date"] for _, r in done if r.get("date")), default=None),
            "answers_to": max((r["date"] for _, r in done if r.get("date")), default=None),
            "per_question": {i["id"]: {"correct": s["correct"], "refused": s["refused"]} for i, _, s in scored},
        }
    return summary


# ------------------------------------------------------------------- running

def load_cache(config):
    path = CACHE_DIR / f"{config}.json"
    return path, (json.loads(path.read_text(encoding="utf-8")) if path.exists() else {})


def save(path, cache):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")


def to_passage_citations(answer, selected):
    """The RAG's [n] citations rewritten as [passage:<chunk id>] (an [n] out of range becomes [passage:invalid-n])."""
    def replace(m):
        n = int(m.group(1))
        return f"[passage:{selected[n - 1]['id']}]" if 1 <= n <= len(selected) else f"[passage:invalid-{n}]"
    return re.sub(r"\[(\d+)\]", replace, answer)


def run_rag(items, refresh, checker):
    """rag_only: graph.GRAPH, the existing pipeline. Gemini calls are counted by wrapping the client's method."""
    import ask
    import graph
    from agent.graph_agent import citations

    usage = {"calls": 0, "input": 0, "output": 0}
    real = ask.client.models.generate_content

    def counted(*args, **kwargs):
        response = real(*args, **kwargs)
        u = response.usage_metadata
        usage["calls"] += 1
        if u:
            usage["input"] += u.prompt_token_count or 0
            usage["output"] += (u.candidates_token_count or 0) + (u.thoughts_token_count or 0)
        return response

    ask.client.models.generate_content = counted
    path, cache = load_cache("rag_only")
    for n, item in enumerate(items, 1):
        q = item["question"]
        if q in cache and not refresh:
            continue
        usage.update(calls=0, input=0, output=0)
        start = time.perf_counter()
        try:
            state = graph.GRAPH.invoke({"question": q, "previous": None})
        except ask.GeminiUnavailable as e:
            print(f"[rag_only {n:2}] SKIPPED, Gemini unavailable: {e.user_message[:60]}")
            continue
        seconds = time.perf_counter() - start
        answer, selected = state["answer"], state["selected"]
        rewritten = to_passage_citations(answer, selected)
        grounding = None if is_refusal(answer) else checker(rewritten, [], {c["id"]: c["text"] for c in selected})
        cache[q] = {"question": q, "config": "rag_only", "answer": answer, "refused": is_refusal(answer),
                    "citations": [] if is_refusal(answer) else citations(rewritten),
                    "sources": [{"source": c["source"], "page": c["page"]} for c in state["sources"]],
                    "grounding": grounding, "retried": bool(state.get("retried")), "llm_calls": usage["calls"],
                    "input_tokens": usage["input"], "output_tokens": usage["output"],
                    "seconds": round(seconds, 2), "date": datetime.now().isoformat(timespec="seconds")}
        save(path, cache)
        print(f"[rag_only {n:2}] {seconds:5.1f}s {usage['calls']} call(s)  {q}")
        time.sleep(RAG_PAUSE)


async def run_agents(configs, items, refresh, checker):
    from agent.graph_agent import ALL_TOOLS, GRAPH_TOOLS, GraphAgent, mcp_tools
    from agent.llm import GeminiLLM, LLMUnavailable

    llm = GeminiLLM()
    async with mcp_tools() as client:
        # warm-up, not timed: the server loads the embedding model on its first search (rag_only loads it at import)
        await client.call_tool("search_documents", {"question": "stage", "k": 1})
        for config in configs:
            agent = GraphAgent(client, llm, tools=GRAPH_TOOLS if config == "graph_only" else ALL_TOOLS,
                               checker=checker, enforce=config == "graph_rag")
            path, cache = load_cache(config)
            for n, item in enumerate(items, 1):
                q = item["question"]
                if q in cache and not refresh:
                    continue
                try:
                    result = await agent.ask(q)
                except LLMUnavailable as e:
                    print(f"[{config} {n:2}] SKIPPED: {str(e)[:80]}")
                    continue
                cache[q] = {**result, "config": config, "date": datetime.now().isoformat(timespec="seconds")}
                save(path, cache)
                print(f"[{config} {n:2}] {result['seconds']:5.1f}s {result['llm_calls']} call(s) "
                      f"{len(result['tool_calls'])} tool(s)  {q}")


# ------------------------------------------------------------------- reports

def pct(value):
    return "n/a" if value is None else f"{100 * value:.0f}%"


def markdown(summary, command, run_dates):
    rows = [
        ("Answers produced", lambda s: f"{s['answers_from'][:16].replace('T', ' ')} to {s['answers_to'][11:16]}"
         if s["answers_from"] else "n/a"),
        ("Questions answered (of 50)", lambda s: f"{s['answered']}"),
        ("Correct, all questions", lambda s: pct(s["correct_all"])),
        ("Correct, 30 existing questions", lambda s: pct(s["correct_existing"])),
        ("Correct, 20 graph questions", lambda s: pct(s["correct_graph"])),
        ("Expected names found (7 list questions, recall)", lambda s: pct(s["list_recall"])),
        ("Grounding rate (verified ids and numbers)", lambda s: f"{pct(s['grounding_rate'])} of {s['grounding_checks']}"),
        ("Answers with every check verified", lambda s: pct(s["fully_grounded_answers"])),
        ("Refusal correct (10 questions to refuse)", lambda s: pct(s["refusal_correct"])),
        ("False refusals (40 answerable questions)", lambda s: pct(s["false_refusals"])),
        ("Average latency per answer", lambda s: "n/a" if s["avg_seconds"] is None else f"{s['avg_seconds']:.1f} s"),
        ("Average tokens per answer (input + output)",
         lambda s: "n/a" if s["avg_tokens"] is None else f"{s['avg_tokens']:,.0f}".replace(",", " ")),
        ("Average Gemini calls per answer", lambda s: "n/a" if s["avg_llm_calls"] is None else f"{s['avg_llm_calls']:.1f}"),
    ]
    lines = ["| Metric | " + " | ".join(CONFIGS) + " |", "|---|" + "---|" * len(CONFIGS)]
    lines += [f"| {name} | " + " | ".join(f(summary[c]) for c in CONFIGS) + " |" for name, f in rows]
    return "\n".join([
        "# GraphRAG evaluation results", "",
        f"Generated {datetime.now():%Y-%m-%d %H:%M} by `{command}` from the cached answers.",
        f"Answers produced between {run_dates[0]} and {run_dates[1]} (real Gemini calls, temperature 0 for the agent).",
        "", *lines, "",
        "- rag_only: the existing pipeline (`graph.py`); graph_only: agent, 3 graph tools, grounding computed but not "
        "enforced; graph_rag: agent, 4 tools, grounding enforced (one retry, then refusal).",
        "- Correctness, existing questions: `evaluate_answers.score` (every expected fact in the answer; refusal for the "
        "5 questions to refuse). Graph questions: every expected name or number in the answer, no course of another "
        "semester or option (lists), refusal for the 5 trick questions. Text matching, no LLM judge.",
        "- Grounding rate: checks of `agent/grounding.py` on the non-refused answers (each cited id exists; each number "
        "of hours or credits matches a cited source). rag_only's [n] citations are mapped to their passages first.",
        "- Per-question results: `eval/results.json`.",
    ]) + "\n"


def write_reports(items, command):
    from kg.load_graph import build, read_sources

    chunks, documents = read_sources()
    data, _ = build(chunks, documents)
    filiere_documents = {i: p["document"] for i, p in data.nodes["Filiere"].items()}
    chunk_sources = [c["source"] for c in chunks]
    caches = {c: load_cache(c)[1] for c in CONFIGS}
    summary = summarize(items, caches, chunk_sources, filiere_documents)
    dates = sorted(r["date"] for cache in caches.values() for r in cache.values())
    run_dates = (dates[0], dates[-1]) if dates else ("n/a", "n/a")
    RESULTS_JSON.write_text(json.dumps({"generated": datetime.now().isoformat(timespec="seconds"),
                                        "command": command, "answers_from": run_dates[0], "answers_to": run_dates[1],
                                        "configs": summary}, ensure_ascii=False, indent=1), encoding="utf-8")
    RESULTS_MD.write_text(markdown(summary, command, run_dates), encoding="utf-8")
    print(markdown(summary, command, run_dates))


def main(argv):
    parser = argparse.ArgumentParser(description="Compare rag_only, graph_only and graph_rag.")
    parser.add_argument("--configs", nargs="+", choices=CONFIGS, default=list(CONFIGS))
    parser.add_argument("--only", action="append", help="only the questions containing this text (repeatable)")
    parser.add_argument("--report", action="store_true", help="reports from the cache only, no API call")
    parser.add_argument("--refresh", action="store_true", help="ask again even if cached")
    args = parser.parse_args(argv)

    import logging

    import config  # noqa: F401  (.env)
    # every Gemini call (model, tokens, seconds) and every grounding failure, for reading afterwards
    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, filename=ROOT / "logs" / "compare_configs.log", encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    items = load_questions()
    if not args.report:
        from agent.grounding import Checker, GraphLookup

        selected = [i for i in items if not args.only or any(o.lower() in i["question"].lower() for o in args.only)]
        checker = Checker(GraphLookup())
        agent_configs = [c for c in args.configs if c != "rag_only"]
        if agent_configs:
            asyncio.run(run_agents(agent_configs, selected, args.refresh, checker))
        if "rag_only" in args.configs:
            run_rag(selected, args.refresh, checker)
    write_reports(items, "python -m eval.compare_configs" + ("".join(f" {a}" for a in argv) if argv else ""))


if __name__ == "__main__":
    main(sys.argv[1:])

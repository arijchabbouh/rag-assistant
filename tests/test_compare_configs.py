"""eval/compare_configs.py scoring (no API call) and eval/graph_questions.json kept in sync with the graph."""
import json
from pathlib import Path

import pytest

from eval import compare_configs as cc

ROOT = Path(__file__).resolve().parent.parent
REFUSAL = "Je ne trouve pas cette information dans les documents officiels."

LIST_Q = {"set": "graph", "kind": "list", "expected": ["Analyse numérique 1", "Bases de données"],
          "distractors": ["Analyse numérique", "Big Data"], "refuse": False}


def test_list_needs_every_name_and_no_distractor():
    good = "- Analyse numerique 1 [node:gsil/s2/x]\n- Bases de données [node:gsil/s2/y]"
    assert cc.score_graph(LIST_Q, good) == {"correct": True, "refused": False, "recall": 1.0, "extra": []}
    partial = cc.score_graph(LIST_Q, "- Bases de données")
    assert not partial["correct"] and partial["recall"] == 0.5
    extra = cc.score_graph(LIST_Q, good + "\n- Big Data")
    assert not extra["correct"] and extra["extra"] == ["big data"]


def test_value_and_count_ignore_digits_inside_citations():
    value = {"set": "graph", "kind": "value", "expected": [67.5], "refuse": False}
    assert cc.score_graph(value, "Elle dure 67,5 h [node:informatique/s2/ue-tc-8/poo].")["correct"]
    assert not cc.score_graph(value, "Elle dure 45 h [passage:675].")["correct"]
    count = {"set": "graph", "kind": "count", "expected": [4], "refuse": False}
    assert cc.score_graph(count, "L'UE contient 4 matières [node:informatique/s2/ue-tc-10].")["correct"]
    assert not cc.score_graph(count, "Voir [node:a/s4/ue-4-4] et [4].")["correct"]


def test_trick_question_needs_the_refusal():
    trick = {"set": "graph", "kind": "refusal", "expected": None, "refuse": True}
    assert cc.score_graph(trick, REFUSAL)["correct"]
    assert cc.score_graph(trick, "Je ne trouve pas cette information dans les documents fournis.")["correct"]
    assert not cc.score_graph(trick, "La chimie organique dure 45 h.")["correct"]


def test_existing_question_uses_evaluate_answers_and_agent_citations():
    item = {"set": "existing", "question": "q", "should_refuse": False, "must_contain": [["22,5", "22.5"]],
            "must_cite": "PE_Informatique", "refuse": False}
    record = {"answer": "Web Basics dure 22,5 h [node:informatique/s2/ue-tc-10/web-basics].",
              "citations": [{"type": "node", "id": "informatique/s2/ue-tc-10/web-basics"}]}
    result = cc.score(item, record, [], {"informatique": "PE_Informatique_Janvier_2026.pdf"})
    assert result["correct"] and not result["refused"]


def test_cited_files_maps_passages_and_nodes():
    record = {"citations": [{"type": "passage", "id": 1}, {"type": "node", "id": "gsil/s1/x"}]}
    assert cc.cited_files(record, ["a.pdf", "b.pdf"], {"gsil": "PE_GSIL.pdf"}) == ["b.pdf", "PE_GSIL.pdf"]


def test_rag_citations_become_passage_ids():
    selected = [{"id": 40}, {"id": 7}]
    assert cc.to_passage_citations("A [2], B [1], C [3].", selected) == \
        "A [passage:7], B [passage:40], C [passage:invalid-3]."


def test_summarize_counts_only_real_measurements():
    items = [{**LIST_Q, "id": "g1", "question": "q1"},
             {"set": "graph", "kind": "refusal", "expected": None, "refuse": True, "id": "g2", "question": "q2"}]
    caches = {"graph_rag": {
        "q1": {"answer": "Analyse numérique 1, Bases de données [node:x]", "seconds": 2.0, "input_tokens": 100,
               "output_tokens": 20, "llm_calls": 2, "grounding": {"ok": True, "verified": 1, "total": 1}},
        "q2": {"answer": REFUSAL, "seconds": 1.0, "input_tokens": 50, "output_tokens": 10, "llm_calls": 1,
               "grounding": None}}}
    s = cc.summarize(items, caches, [], {})
    g = s["graph_rag"]
    assert g["answered"] == 2 and g["correct_all"] == 1.0 and g["refusal_correct"] == 1.0
    assert g["grounding_rate"] == 1.0 and g["avg_seconds"] == 1.5 and g["avg_tokens"] == 90
    assert s["rag_only"]["answered"] == 0 and s["rag_only"]["correct_all"] is None    # nothing invented


def test_questions_file_has_20_questions_and_5_tricks():
    items = cc.load_questions()
    graph = [i for i in items if i["set"] == "graph"]
    assert len(items) == 50 and len(graph) == 20
    assert sum(i["refuse"] for i in items) == 10


def test_graph_questions_match_the_graph():
    """The stored expected answers are what the stored Cypher queries return today."""
    from eval import make_graph_questions
    from mcp_server import server
    try:
        server.run_query("RETURN 1")
    except server.GraphUnavailable:
        pytest.skip("Neo4j not reachable")
    stored = json.loads((ROOT / "eval" / "graph_questions.json").read_text(encoding="utf-8"))["questions"]
    from kg.load_graph import connect
    driver = connect()
    with driver.session() as session:
        fresh = make_graph_questions.generate(session)
    driver.close()
    assert [(q["id"], q["expected"]) for q in stored] == [(q["id"], q["expected"]) for q in fresh]

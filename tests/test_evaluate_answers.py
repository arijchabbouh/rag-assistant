"""evaluate_answers.py: scoring rules and eval_answers.json consistency (no Gemini call)."""
import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)

import evaluate_answers as ea  # noqa: E402  (does not import the pipeline)

ITEMS = json.loads((ROOT / "eval_answers.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("fact, answer, found", [
    (["17 nov"], "Le forum a lieu le 17-nov.", True),                      # dash = space
    (["17 nov"], "Le Forum des entreprises a lieu le 17 Novembre [1].", True),
    (["re:14\\D{1,6}26 juin"], "du 14 au 26 juin", True),
    (["65 %", "65%"], "soit 65 % examen", True),
    (["zero", "0/20"], "la note zéro", True),                                # accents ignored
    (["re:coefficient\\D{0,25}\\b2\\b(?![.,]\\d)"], "Le coefficient est de 2,5", False),   # 2,5 is not 2
    (["re:coefficient\\D{0,25}\\b2\\b(?![.,]\\d)"], "Son coefficient est de 2 [1].", True),
    ("b2", "niveau B2 en anglais", True),
    ("b2", "niveau C1", False),
])
def test_fact_found(fact, answer, found):
    assert ea.fact_found(fact, answer) is found


def test_refusal_detection():
    assert ea.is_refusal("Je ne trouve pas cette information dans les documents fournis.")
    assert ea.is_refusal("« Je ne trouve pas cette information dans les documents fournis. »\n\nEssayez...")
    assert not ea.is_refusal("Le forum a lieu le 17 novembre [1].")


def test_score_counts_false_refusal_and_invention():
    answerable = {"must_contain": [["17 nov"]], "must_cite": "Calendrier", "should_refuse": False}
    refusal = {"answer": "Je ne trouve pas cette information dans les documents fournis.", "sources": []}
    s = ea.score(answerable, refusal)
    assert s["false_refusal"] and not s["facts_ok"] and not s["refusal_ok"]
    to_refuse = {"must_contain": [], "must_cite": None, "should_refuse": True}
    s = ea.score(to_refuse, {"answer": "Le menu est...", "sources": []})
    assert s["invention"] and not s["refusal_ok"]


def test_excerpts_are_read_back_from_the_prompt():
    prompt = ("RULES\n\nEXTRAITS :\n\n[1] (a.pdf, page 1)\nligne un\n\nsuite\n\n[2] (b.pdf, page 3, DOCUMENT ARCHIVÉ)\n"
              "deux\n\nQUESTION : q\n\nRÉPONSE :")
    assert ea.excerpts_of(prompt) == [
        {"n": 1, "header": "a.pdf, page 1", "text": "ligne un\n\nsuite"},
        {"n": 2, "header": "b.pdf, page 3, DOCUMENT ARCHIVÉ", "text": "deux"},
    ]


# ------------------------------------------------------------------ the question file itself

def test_thirty_questions_with_the_five_types():
    assert len(ITEMS) == 30
    assert {i["type"] for i in ITEMS} == {"direct", "paraphrase", "noisy", "a_refuser", "archive"}
    assert len({i["question"] for i in ITEMS}) == 30
    assert sum(i["origin"].startswith("eval_questions") for i in ITEMS) == 20


@pytest.mark.skipif(not (ROOT / "chunks.json").exists(), reason="chunks.json missing")
def test_every_expected_fact_is_in_its_cited_chunk():
    chunks = {c["id"]: c for c in json.loads((ROOT / "chunks.json").read_text(encoding="utf-8"))}
    for item in ITEMS:
        if item["should_refuse"]:
            assert not item["must_contain"] and "evidence" not in item
            continue
        chunk = chunks[item["evidence"]["chunk_id"]]
        assert item["must_cite"].lower() in chunk["source"].lower(), item["question"]
        for fact in item["must_contain"]:
            assert ea.fact_found(fact, chunk["text"]), (item["question"], fact)


def test_refusal_questions_have_no_answer_in_the_chunks():
    if not (ROOT / "chunks.json").exists():
        pytest.skip("chunks.json missing")
    text = " ".join(c["text"] for c in json.loads((ROOT / "chunks.json").read_text(encoding="utf-8")))
    for word in ("cantine", "menu", "salaire", "météo"):
        assert not re.search(word, text, re.I), word


# ------------------------------------------------------------------ grid fix 2026-11-20 (Lean Management)

LEAN = next(i for i in ITEMS if "Lean Management" in i["question"])["must_contain"][0]


@pytest.mark.parametrize("answer, found", [
    # the two real answers (semantic, hybrid+rerank) and the chunk itself
    ("Le coefficient du cours de Lean Management dans l'option Qualité & Maintenance est de 2 [1].", True),
    ("Le coefficient du cours de Lean Management dans l'option Qualité & Maintenance (troisième année, "
     "semestre 5) est de 2 [1].", True),
    ("Crédits/coefficient : 2. Évaluation : contrôle continu (projet), examen.", True),
    ("Son coefficient est de 2 [1].", True),
    # another number next to it must not be accepted
    ("Le coefficient est de 2,5 [1].", False),
    ("Le coefficient est de 12.", False),
    ("Le coefficient de l'UE est de 5 ; le cours dure 2 semaines.", False),
    ("Le coefficient est de 3, et l'examen compte pour 2.", False),
    ("Le coefficient (UE 5,5) est de 3, puis 2.", False),
    ("Le coefficient est de 2 heures.", False),
])
def test_lean_management_regex(answer, found):
    assert ea.fact_found(LEAN, answer) is found


def test_continuous_assessment_expects_35_only():
    item = next(i for i in ITEMS if i["question"].startswith("Quel est le pourcentage du contrôle continu"))
    assert item["must_contain"] == [["35 %", "35%"]]

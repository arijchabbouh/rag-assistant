"""agent/grounding.py with fake answers and a fake graph, and the agent's retry / refusal on a failed check."""
import asyncio
import json

import pytest

from agent import grounding
from agent.graph_agent import REFUSAL, GraphAgent
from agent.grounding import Checker
from tests.test_agent import POO, POO_INFO, FakeLLM, FakeMCP, text_answer, tool_call

UE = "informatique/s2/ue-tc-8"
NODES = {
    POO: {"label": "Matiere", "nom": "Programmation Orientée Objet C++", "ci": 45.0, "tp": 22.5, "total": 67.5,
          "credits_coefficient": 3.0},
    UE: {"label": "UE", "code": "UE TC.8", "coefficient": 6.0},
}
PASSAGES = {338: "... Matière : Programmation Orientée Objet C++. Volume horaire : C.I 45 h, TP 22,5 h ; total 67,5 h."}


class FakeLookup:
    def __init__(self):
        self.asked = []

    def nodes(self, ids):
        return {i: NODES[i] for i in ids if i in NODES}

    def passages(self, ids):
        self.asked.append(list(ids))
        return {i: PASSAGES[i] for i in ids if i in PASSAGES}


@pytest.fixture(autouse=True)
def failure_log(tmp_path, monkeypatch):
    path = tmp_path / "failures.jsonl"
    monkeypatch.setattr(grounding, "FAILURE_LOG", path)
    return path


def check(answer, passages=None):
    return Checker(FakeLookup())(answer, [], passages if passages is not None else {})


# ------------------------------------------------------------------- the checker alone

def test_valid_citation_and_numbers():
    result = check(f"La POO dure 67,5 h (C.I 45 h, TP 22.5 h) et vaut 3 crédits [node:{POO}].")
    assert result["ok"] and result["total"] == 5 and result["verified"] == 5   # 1 id + 4 numbers


def test_invented_id(failure_log):
    result = check("La POO dure 67,5 h [node:informatique/s2/ue-tc-8/poo-inventee].")
    assert not result["ok"]
    reasons = [f["reason"] for f in result["failures"]]
    assert any("n'existe pas dans le graphe" in r for r in reasons)
    assert any("67.5 h" in r for r in reasons)            # no real source left for the number
    logged = json.loads(failure_log.read_text(encoding="utf-8").splitlines()[0])
    assert logged["failures"] and "poo-inventee" in logged["answer"]


def test_wrong_number():
    result = check(f"La POO dure 60 h et vaut 3 crédits [node:{POO}].")
    assert not result["ok"]
    [failure] = result["failures"]
    assert failure["type"] == "number" and failure["value"] == "60 h"


def test_wrong_credits():
    result = check(f"Crédits/coefficient : 4 [node:{POO}].")
    assert [f["value"] for f in result["failures"]] == ["4 crédits"]


def test_ue_coefficient_needs_the_ue_node():
    assert check(f"L'UE TC.8 a un coefficient de 6 [node:{UE}].")["ok"]
    assert not check(f"L'UE TC.8 a un coefficient de 6 [node:{POO}].")["ok"]


def test_number_without_citation_on_its_line():
    result = check(f"La POO est en semestre 2 [node:{POO}].\nElle dure 67,5 h.")
    assert [f["value"] for f in result["failures"]] == ["67.5 h"]


def test_sentence_without_citation_uses_its_line():
    assert check(f"Elle dure 67,5 h. Source : [node:{POO}]")["ok"]


def test_no_citation_at_all():
    result = check("La POO est un cours de deuxième semestre.")
    assert [f["type"] for f in result["failures"]] == ["citation"]


def test_passage_must_have_been_retrieved():
    assert not check("Le forum a lieu le 17 novembre [passage:999].", passages={338: None})["ok"]


def test_passage_numbers_are_read_from_its_text():
    lookup = FakeLookup()
    result = Checker(lookup)("La POO compte 22,5 h de TP [passage:338].", [], {338: None})
    assert result["ok"] and lookup.asked == [[338]]       # text fetched because the tool gave only the id
    assert not check("La POO compte 30 h de TP [passage:338].", passages=PASSAGES)["ok"]


def test_numbers_without_unit_are_not_checked():
    assert check(f"| Programmation Orientée Objet C++ | 99 | [node:{POO}] |")["ok"]


def test_unreadable_graph_fails_the_check():
    class Down:
        def nodes(self, ids):
            raise ConnectionError("down")
    result = Checker(Down())(f"La POO [node:{POO}].", [], {})
    assert not result["ok"] and result["failures"][0]["type"] == "lookup"


# ------------------------------------------------------------------- inside the agent

def agent(llm, enforce=True):
    return GraphAgent(FakeMCP({"get_course_info": POO_INFO}), llm, checker=Checker(FakeLookup()), enforce=enforce)


def ask(a):
    return asyncio.run(a.ask("Combien d'heures dure la POO ?"))


def test_failed_check_retries_once_with_feedback_then_passes():
    llm = FakeLLM(tool_call("get_course_info", matiere="POO"),
                  text_answer(f"La POO dure 60 h [node:{POO}]."),
                  text_answer(f"La POO dure 67,5 h [node:{POO}]."))
    result = ask(agent(llm))
    assert result["answer"] == f"La POO dure 67,5 h [node:{POO}]."
    assert result["retried"] and result["grounding"]["ok"]
    feedback = llm.sent[2]["contents"][-1].parts[0].text
    assert "60 h" in feedback and REFUSAL in feedback


def test_failed_check_twice_gives_the_refusal():
    llm = FakeLLM(tool_call("get_course_info", matiere="POO"),
                  text_answer(f"La POO dure 60 h [node:{POO}]."),
                  text_answer(f"La POO dure 61 h [node:{POO}]."))
    result = ask(agent(llm))
    assert result["answer"] == REFUSAL and result["refused"] and result["grounding"]["refused"]
    assert result["citations"] == []


def test_not_enforced_returns_the_answer_with_its_check():
    llm = FakeLLM(tool_call("get_course_info", matiere="POO"), text_answer(f"La POO dure 60 h [node:{POO}]."))
    result = ask(agent(llm, enforce=False))
    assert result["answer"].startswith("La POO dure 60 h") and not result["grounding"]["ok"]
    assert not result["retried"]


def test_refusal_is_not_checked():
    result = ask(agent(FakeLLM(text_answer(REFUSAL))))
    assert result["refused"] and result["grounding"] is None

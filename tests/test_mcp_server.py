"""mcp_server/server.py: the 4 tools, called through the MCP protocol (in-process client, no subprocess).
Graph tools are skipped when Neo4j is not reachable; search_documents needs chunks.json and embeddings.npy."""
import asyncio
import json
from pathlib import Path

import pytest
from mcp import Client

from mcp_server import server

ROOT = Path(__file__).resolve().parent.parent


def call(tool, **arguments):
    """Call one tool through an MCP client and decode its JSON result."""
    async def go():
        async with Client(server.mcp) as client:
            result = await client.call_tool(tool, arguments)
            return result
    result = asyncio.run(go())
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


def neo4j_up():
    try:
        server.run_query("RETURN 1 AS ok")
        return True
    except server.GraphUnavailable:
        return False


needs_neo4j = pytest.mark.skipif(not neo4j_up(), reason="Neo4j not reachable (docker compose up -d neo4j)")
needs_index = pytest.mark.skipif(not ((ROOT / "chunks.json").exists() and (ROOT / "embeddings.npy").exists()),
                                 reason="chunks.json / embeddings.npy missing")
POO = "informatique/s2/ue-tc-8/programmation-orientee-objet-c"


def test_the_server_lists_the_4_tools():
    async def go():
        async with Client(server.mcp) as client:
            return await client.list_tools()
    names = {t.name for t in asyncio.run(go()).tools}
    assert names == {"list_courses", "get_course_info", "get_ue", "search_documents"}


def test_unreachable_neo4j_gives_an_error_message(monkeypatch):
    def down(*args, **kwargs):
        raise server.GraphUnavailable("ServiceUnavailable: connection refused")
    monkeypatch.setattr(server, "run_query", down)
    result = call("get_course_info", matiere="Big Data")
    assert "n'est pas joignable" in result["error"]


# ------------------------------------------------------------------- list_courses

@needs_neo4j
def test_list_courses_returns_courses_with_node_and_passage_ids():
    result = call("list_courses", filiere="génie informatique", semestre=2)
    assert result["filiere"]["id"] == "informatique"
    courses = {m["id"]: m for v in result["versions"] for m in v["matieres"]}
    assert POO in courses
    assert courses[POO]["ue"] == "UE TC.8" and courses[POO]["passage_ids"]


@needs_neo4j
def test_list_courses_option_keeps_only_that_option():
    result = call("list_courses", filiere="gsil", semestre=5, option="logistique")
    assert {m["option"] for v in result["versions"] for m in v["matieres"]} == {"Logistique"}


@needs_neo4j
def test_list_courses_two_versions_of_infotroniques_s5():
    result = call("list_courses", filiere="infotroniques", semestre=5)
    assert {v["applique_pour"] for v in result["versions"]} == {"AU 24-25", "AU 25-26"}


@needs_neo4j
@pytest.mark.parametrize("arguments, message, key", [
    ({"filiere": "génie civil", "semestre": 1}, "Filière inconnue", "filieres_disponibles"),
    ({"filiere": "info", "semestre": 1}, "plusieurs filières", "candidates"),
    ({"filiere": "informatique", "semestre": 7}, "Pas de semestre 7", "semestres_disponibles"),
    ({"filiere": "gsil", "semestre": 5, "option": "aéronautique"}, "Pas d'option", "options_disponibles"),
])
def test_list_courses_unknown_inputs(arguments, message, key):
    result = call("list_courses", **arguments)
    assert message in result["error"] and result[key]


# ------------------------------------------------------------------- get_course_info

@needs_neo4j
def test_get_course_info_exact_name():
    result = call("get_course_info", matiere="Programmation Orientée Objet C++")
    [match] = result["matches"]
    assert match["id"] == POO
    assert match["volume_horaire"]["total"] == 67.5 and match["credits_coefficient"] == 3.0
    assert match["passage_ids"]


@needs_neo4j
def test_get_course_info_ignores_case_and_accents():
    assert call("get_course_info", matiere="programmation orientee objet c++")["matches"][0]["id"] == POO


@needs_neo4j
def test_get_course_info_returns_every_program():
    result = call("get_course_info", matiere="Basic English")
    assert {m["filiere"]["id"] for m in result["matches"]} == {"gsil", "informatique", "infotroniques",
                                                                 "mecatronique"}


@needs_neo4j
def test_get_course_info_unknown_course_suggests_names():
    result = call("get_course_info", matiere="Programmation Orientee Objet C+")   # typo
    assert result["matches"][0]["id"] == POO                                    # "contains" match
    result = call("get_course_info", matiere="Chimie organique")
    assert "Aucune matière" in result["error"]


# ------------------------------------------------------------------- get_ue

@needs_neo4j
def test_get_ue_gives_the_ue_and_its_courses():
    [ue] = call("get_ue", matiere="Programmation Orientée Objet C++")["ues"]
    assert ue["id"] == "informatique/s2/ue-tc-8" and ue["code"] == "UE TC.8" and ue["coefficient_ue"] == 6.0
    assert "coefficient" not in ue          # named coefficient_ue, apart from the courses' credits_coefficient
    assert POO in {m["id"] for m in ue["matieres"]} and len(ue["matieres"]) > 1


@needs_neo4j
def test_get_ue_unreliable_name_is_empty():
    [ue] = call("get_ue", matiere="Commande robuste")["ues"]
    assert ue["code"] == "UE 3.6*" and ue["nom"] is None


# ------------------------------------------------------------------- search_documents

@needs_index
def test_search_documents_returns_passage_ids():
    result = call("search_documents", question="quand est le forum des entreprises", k=3)
    assert len(result["passages"]) == 3
    chunks = json.loads((ROOT / "chunks.json").read_text(encoding="utf-8"))
    for p in result["passages"]:
        assert chunks[p["passage_id"]]["text"] == p["text"]       # passage id = chunk id
    assert any("Forum des entreprises" in p["text"] for p in result["passages"])


@needs_index
def test_search_documents_archive_filter_reads_the_students_question():
    """Regression (2026-12-28 evaluation): the agent rewrote "En 2017, quelles entreprises accueillaient les stagiaires
    du département informatique ?" as the query below, which lost the "en 2017" of the archive filter, so the archived
    2017 brochure (the only source of the answer) was never searched and the agent refused."""
    query = "entreprises accueil stagiaires département informatique 2017"
    student = "En 2017, quelles entreprises accueillaient les stagiaires du département informatique ?"
    without = call("search_documents", question=query)
    assert all(p["status"] == "actuel" for p in without["passages"])
    with_student = call("search_documents", question=query, student_question=student)
    assert any(p["status"] == "archive" for p in with_student["passages"])


@needs_index
def test_search_documents_default_k_follows_the_rag():
    assert len(call("search_documents", question="quand est le forum des entreprises")["passages"]) == 8
    listing = call("search_documents", question="dates du calendrier",
                   student_question="quelles sont toutes les dates du calendrier")
    assert len(listing["passages"]) == 25


@pytest.mark.parametrize("arguments, message", [
    ({"question": "  ", "k": 5}, "vide"),
    ({"question": "stage", "k": 0}, "k doit être"),
    ({"question": "stage", "k": 50}, "k doit être"),
])
def test_search_documents_bad_inputs(arguments, message):
    assert message in call("search_documents", **arguments)["error"]

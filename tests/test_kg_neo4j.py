"""kg/load_graph.py, Neo4j part: the real data loaded into a running Neo4j. Skipped when Neo4j is not reachable.

These tests write the real graph into the database of docker-compose.yml (MERGE, so loading again changes nothing).
"""
from pathlib import Path

import pytest

from kg.load_graph import build, connect, counts, load, read_sources

ROOT = Path(__file__).resolve().parent.parent
if not (ROOT / "chunks.json").exists():
    pytest.skip("chunks.json missing", allow_module_level=True)


@pytest.fixture(scope="module")
def driver():
    try:
        d = connect()
    except (SystemExit, Exception) as error:   # no password, or Neo4j not started
        pytest.skip(f"Neo4j not reachable: {error}")
    yield d
    d.close()


@pytest.fixture(scope="module")
def data():
    return build(*read_sources())[0]


def test_loading_twice_gives_the_same_graph(driver, data):
    load(driver, data)
    first = counts(driver)
    load(driver, data)
    assert counts(driver) == first


def test_database_counts_match_the_parsed_data(driver, data):
    load(driver, data)
    nodes, rels = counts(driver)
    assert nodes == {label: len(ids) for label, ids in data.nodes.items()}
    expected_rels = {}
    for rel in data.rels:
        expected_rels[rel[0]] = expected_rels.get(rel[0], 0) + 1
    assert rels == expected_rels


def test_constraints_exist(driver, data):
    load(driver, data)
    with driver.session() as session:
        names = {r["name"] for r in session.run("SHOW CONSTRAINTS YIELD name")}
    assert {"filiere_id", "semestre_id", "option_id", "ue_id", "matiere_id", "document_id", "passage_id"} <= names


def test_a_course_is_reachable_from_its_program(driver, data):
    load(driver, data)
    query = ("MATCH (:Filiere {id: 'informatique'})-[:A_SEMESTRE]->(:Semestre {numero: 2})"
             "-[:CONTIENT_UE]->(:UE)-[:CONTIENT]->(m:Matiere {nom: 'Programmation Orientée Objet C++'})"
             "<-[:MENTIONNE]-(p:Passage)-[:EXTRAIT_DE]->(d:Document) RETURN m.credits_coefficient AS c, d.id AS doc")
    with driver.session() as session:
        rows = session.run(query).data()
    assert rows and all(r["c"] == 3.0 and r["doc"] == "PE_Informatique_Janvier_2026.pdf" for r in rows)

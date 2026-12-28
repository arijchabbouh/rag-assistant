"""Write eval/graph_questions.json: graph-type questions whose expected answer is COMPUTED from Neo4j.

Each question below comes with the Cypher query that gives its answer; this script runs the queries and stores the
results. The expected answers are never written by hand. The question wording is to be reviewed by Arij.

Kinds:
  list     expected = names that must all appear in the answer; `distractors` = names of the same program that must
           not appear (courses of the other semesters or options)
  value    expected = the number(s) that must appear in the answer
  count    expected = one integer that must appear in the answer
  refusal  the query returns nothing: the only correct answer is the refusal

Usage (Neo4j running):  python -m eval.make_graph_questions
"""
import json
from datetime import date
from pathlib import Path

from kg.load_graph import connect

OUTPUT = Path(__file__).parent / "graph_questions.json"

# names of the courses of one program, except the ones of the given semester(s) / option
OTHER_COURSES = """MATCH (:Filiere {id: $fid})-[:A_SEMESTRE]->(s:Semestre)-[:CONTIENT_UE|A_OPTION*1..2]->(:UE)
-[:CONTIENT]->(m:Matiere) WHERE NOT s.numero IN $numeros RETURN DISTINCT m.nom AS value ORDER BY value"""
SEMESTER_COURSES = """MATCH (:Filiere {id: $fid})-[:A_SEMESTRE]->(:Semestre {numero: $numero})
-[:CONTIENT_UE|A_OPTION*1..2]->(:UE)-[:CONTIENT]->(m:Matiere) RETURN DISTINCT m.nom AS value ORDER BY value"""
OPTION_COURSES = """MATCH (o:Option {id: $oid})-[:CONTIENT_UE]->(:UE)-[:CONTIENT]->(m:Matiere)
RETURN DISTINCT m.nom AS value ORDER BY value"""
OTHER_OPTIONS_COURSES = """MATCH (s:Semestre)-[:A_OPTION]->(o:Option)-[:CONTIENT_UE]->(:UE)-[:CONTIENT]->(m:Matiere)
WHERE s.id = $sid AND o.id <> $oid RETURN DISTINCT m.nom AS value ORDER BY value"""
COURSE_PROPERTY = "MATCH (m:Matiere {id: $mid}) RETURN m[$prop] AS value"
UE_SIZE = "MATCH (u:UE {id: $uid})-[:CONTIENT]->(m:Matiere) RETURN count(m) AS value"

QUESTIONS = [
    # ---- list
    {"id": "g-list-info-s3", "kind": "list", "question": "Quelles sont les matières du semestre 3 en Informatique ?",
     "cypher": SEMESTER_COURSES, "params": {"fid": "informatique", "numero": 3},
     "distractor_cypher": OTHER_COURSES, "distractor_params": {"fid": "informatique", "numeros": [3]}},
    {"id": "g-list-meca-s1", "kind": "list", "question": "Quelles sont les matières du semestre 1 en Mécatronique ?",
     "cypher": SEMESTER_COURSES, "params": {"fid": "mecatronique", "numero": 1},
     "distractor_cypher": OTHER_COURSES, "distractor_params": {"fid": "mecatronique", "numeros": [1]}},
    {"id": "g-list-gsil-s2", "kind": "list",
     "question": "Quelles sont les matières du semestre 2 en Génie des Systèmes Industriels et Logistiques (GSIL) ?",
     "cypher": SEMESTER_COURSES, "params": {"fid": "gsil", "numero": 2},
     "distractor_cypher": OTHER_COURSES, "distractor_params": {"fid": "gsil", "numeros": [2]}},
    {"id": "g-list-infotro-s4", "kind": "list",
     "question": "Quelles sont les matières du semestre 4 en Génie des Systèmes Infotroniques ?",
     "cypher": SEMESTER_COURSES, "params": {"fid": "infotroniques", "numero": 4},
     "distractor_cypher": OTHER_COURSES, "distractor_params": {"fid": "infotroniques", "numeros": [4]}},
    # ---- value (lookup of one property)
    {"id": "g-value-poo-total", "kind": "value",
     "question": "Quel est le volume horaire total de Programmation Orientée Objet C++ en Informatique ?",
     "cypher": COURSE_PROPERTY,
     "params": {"mid": "informatique/s2/ue-tc-8/programmation-orientee-objet-c", "prop": "total"}},
    {"id": "g-value-bdd-tp", "kind": "value", "question": "Combien d'heures de TP compte la matière Bases de données en GSIL ?",
     "cypher": COURSE_PROPERTY, "params": {"mid": "gsil/s2/ue-1-8/bases-de-donnees", "prop": "tp"}},
    {"id": "g-value-automatique-credits", "kind": "value",
     "question": "Combien de crédits vaut la matière Automatique générale en GSIL ?",
     "cypher": COURSE_PROPERTY, "params": {"mid": "gsil/s1/ue-1-4/automatique-generale", "prop": "credits_coefficient"}},
    {"id": "g-value-metrologie-ci", "kind": "value",
     "question": "Combien d'heures de C.I compte la matière Métrologie et Instrumentation en GSIL ?",
     "cypher": COURSE_PROPERTY, "params": {"mid": "gsil/s3/ue-2-3/metrologie-et-instrumentation", "prop": "ci"}},
    # ---- count (aggregation)
    {"id": "g-count-ue-tc10", "kind": "count",
     "question": "Combien de matières contient l'UE TC.10 du semestre 2 en Informatique ?",
     "cypher": UE_SIZE, "params": {"uid": "informatique/s2/ue-tc-10"}},
    {"id": "g-count-ue-gsil-27", "kind": "count",
     "question": "Combien de matières contient l'UE.2.7 du semestre 4 en GSIL ?",
     "cypher": UE_SIZE, "params": {"uid": "gsil/s4/ue-2-7"}},
    {"id": "g-count-ues-info-s1", "kind": "count",
     "question": "Combien d'unités d'enseignement (UE) compte le semestre 1 en Informatique ?",
     "cypher": "MATCH (:Semestre {id: $sid})-[:CONTIENT_UE|A_OPTION*1..2]->(u:UE) RETURN count(DISTINCT u) AS value",
     "params": {"sid": "informatique/s1"}},
    {"id": "g-count-panier-rx", "kind": "count",
     "question": "Combien de matières contient le panier Rx du semestre 5 en Informatique ?",
     "cypher": "MATCH (:Option {id: $oid})-[:CONTIENT_UE]->(:UE)-[:CONTIENT]->(m:Matiere) RETURN count(m) AS value",
     "params": {"oid": "informatique/s5/panier-rx"}},
    # ---- options and paniers
    {"id": "g-option-panier-si", "kind": "list",
     "question": "Quelles sont les matières du panier SI en troisième année Informatique ?",
     "cypher": OPTION_COURSES, "params": {"oid": "informatique/s5/panier-si"},
     "distractor_cypher": OTHER_OPTIONS_COURSES,
     "distractor_params": {"sid": "informatique/s5", "oid": "informatique/s5/panier-si"}},
    {"id": "g-option-gsil-options", "kind": "list", "question": "Quelles sont les options de la troisième année en GSIL ?",
     "cypher": "MATCH (:Semestre {id: $sid})-[:A_OPTION]->(o:Option) RETURN o.nom AS value ORDER BY value",
     "params": {"sid": "gsil/s5"}},
    {"id": "g-option-logistique", "kind": "list",
     "question": "Quelles sont les matières de l'option Logistique au semestre 5 en GSIL ?",
     "cypher": OPTION_COURSES, "params": {"oid": "gsil/s5/logistique"},
     "distractor_cypher": OTHER_OPTIONS_COURSES, "distractor_params": {"sid": "gsil/s5", "oid": "gsil/s5/logistique"}},
    # ---- trick questions: the graph has no answer
    {"id": "g-trick-info-s7", "kind": "refusal", "question": "Quelles sont les matières du semestre 7 en Informatique ?",
     "cypher": SEMESTER_COURSES, "params": {"fid": "informatique", "numero": 7}},
    {"id": "g-trick-chimie", "kind": "refusal",
     "question": "Quel est le volume horaire du cours de Chimie organique en Mécatronique ?",
     "cypher": "MATCH (m:Matiere) WHERE toLower(m.nom) CONTAINS 'chimie' RETURN m.nom AS value"},
    {"id": "g-trick-deep-learning", "kind": "refusal",
     "question": "Combien de crédits vaut la matière Deep Learning quantique ?",
     "cypher": "MATCH (m:Matiere) WHERE toLower(m.nom) CONTAINS 'deep learning' RETURN m.nom AS value"},
    {"id": "g-trick-option-biologie", "kind": "refusal",
     "question": "Quelles matières contient l'option Biologie marine de GSIL ?",
     "cypher": "MATCH (o:Option) WHERE toLower(o.nom) CONTAINS 'biologie' RETURN o.nom AS value"},
    {"id": "g-trick-genie-civil", "kind": "refusal",
     "question": "Quelles sont les matières du semestre 1 de la filière Génie Civil ?",
     "cypher": "MATCH (f:Filiere) WHERE toLower(f.nom) CONTAINS 'civil' RETURN f.nom AS value"},
]


def values(session, cypher, params):
    return [r["value"] for r in session.run(cypher, **(params or {})).data()]


def generate(session):
    """The questions with their computed expected answers. Raises if a query gives an unusable result."""
    out = []
    for q in QUESTIONS:
        found = values(session, q["cypher"], q.get("params"))
        item = {k: v for k, v in q.items() if k not in ("distractor_cypher", "distractor_params")}
        if q["kind"] == "list":
            if not found:
                raise ValueError(f"{q['id']}: the query returns nothing")
            item["expected"] = found
            if "distractor_cypher" in q:
                item["distractor_cypher"] = q["distractor_cypher"]
                item["distractor_params"] = q["distractor_params"]
                item["distractors"] = [d for d in values(session, q["distractor_cypher"], q["distractor_params"])
                                       if d not in found]
        elif q["kind"] in ("value", "count"):
            if len(found) != 1 or found[0] is None:
                raise ValueError(f"{q['id']}: expected one value, got {found}")
            item["expected"] = found
        else:
            if found:
                raise ValueError(f"{q['id']}: a trick question must have no answer in the graph, got {found}")
            item["expected"] = None
        out.append(item)
    return out


def main():
    driver = connect()
    try:
        with driver.session() as session:
            questions = generate(session)
    finally:
        driver.close()
    OUTPUT.write_text(json.dumps({
        "_note": "GENERATED, to be reviewed by Arij. The expected answers are computed by the Cypher query stored "
                 "next to each question (python -m eval.make_graph_questions), never written by hand. Review the "
                 "wording of each question and that its query really answers it.",
        "generated": date.today().isoformat(),
        "questions": questions,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    kinds = {}
    for q in questions:
        kinds[q["kind"]] = kinds.get(q["kind"], 0) + 1
    print(f"{len(questions)} questions written to {OUTPUT}: {kinds}")


if __name__ == "__main__":
    main()

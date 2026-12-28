"""kg/load_graph.py, parsing part: chunk text -> nodes and relations. No Neo4j needed."""
from pathlib import Path

import pytest

from kg.load_graph import build, number, parse_course, parse_course_list, read_sources, slug

ROOT = Path(__file__).resolve().parent.parent
HAS_CHUNKS = (ROOT / "chunks.json").exists()
needs_chunks = pytest.mark.skipif(not HAS_CHUNKS, reason="chunks.json missing: run chunk_documents.py")

HEAD = "Plan d'études — Formation d'ingénieurs en INFORMATIQUE — première année — Semestre 2 (Validé CS 29 août 2025)"
POO = (f"{HEAD} — UE TC.8 (coefficient UE : 6) — Matière : Programmation Orientée Objet C++. "
       "Volume horaire : C.I 45 h, TP 22,5 h ; total 67,5 h. Crédits/coefficient : 3. "
       "Évaluation : contrôle continu, examen.")


def chunk(i, text, source="PE_Informatique_Janvier_2026.pdf", page=2):
    return {"id": i, "source": source, "page": page, "text": text, "status": "actuel"}


# ------------------------------------------------------------------- small functions

def test_slug_removes_accents_and_punctuation():
    assert slug("UE TC.8") == "ue-tc-8"
    assert slug("UE* ISI6.Panier SI") == "ue-isi6-panier-si"
    assert slug("Qualité & Maintenance") == "qualite-maintenance"


def test_number_reads_both_decimal_separators_and_blank():
    assert number("22,5") == 22.5
    assert number("22.5") == 22.5
    assert number("90*") == 90.0     # footnote mark in the PDF cell
    assert number("") is None
    assert number(None) is None


# ------------------------------------------------------------------- one chunk

def test_parse_course_reads_every_field():
    c = parse_course(POO)
    assert c["filiere"] == "INFORMATIQUE"
    assert c["numero"] == 2 and c["annee"] == "première" and c["option"] is None
    assert c["validation"] == "Validé CS 29 août 2025"
    assert c["ue"] == "UE TC.8" and c["ue_nom"] is None and c["ue_coefficient"] == 6.0
    assert c["nom"] == "Programmation Orientée Objet C++"
    assert (c["ci"], c["tp"], c["td"], c["total"]) == (45.0, 22.5, None, 67.5)
    assert c["credits_coefficient"] == 3.0
    assert c["evaluation"] == "contrôle continu, examen"


def test_parse_course_ue_name_and_coefficient():
    text = POO.replace("(coefficient UE : 6)", "(Transversale, coefficient UE : 4,5)")
    c = parse_course(text)
    assert c["ue_nom"] == "Transversale" and c["ue_coefficient"] == 4.5


def test_parse_course_empty_credits_and_total_only():
    text = POO.replace("C.I 45 h, TP 22,5 h ; total 67,5 h", " ; total 15 h").replace(
        "Crédits/coefficient : 3.", "Crédits/coefficient : .")
    c = parse_course(text)
    assert c["credits_coefficient"] is None          # empty in the PDF: never guessed
    assert c["ci"] is None and c["total"] == 15.0


def test_parse_course_option():
    text = POO.replace("première année —", "troisième année — Option : Qualité & Maintenance —")
    assert parse_course(text)["option"] == "Qualité & Maintenance"


def test_parse_course_ignores_other_chunks():
    assert parse_course("Calendrier de l'année universitaire 26-27 — 17-nov Forum des entreprises") is None
    assert parse_course_list(POO) is None


def test_parse_course_list():
    text = ("Liste des matières — Formation d'ingénieurs en INFORMATIQUE — première année — Semestre 2 : "
            "Programmation Orientée Objet C++; Architecture des ordinateurs.")
    lst = parse_course_list(text)
    assert lst["numero"] == 2
    assert lst["noms"] == ["Programmation Orientée Objet C++", "Architecture des ordinateurs"]


# ------------------------------------------------------------------- build (small, made-up chunks)

def test_build_creates_the_hierarchy_and_links():
    lst = "Liste des matières — Formation d'ingénieurs en INFORMATIQUE — première année — Semestre 2 : " \
          "Programmation Orientée Objet C++."
    data, unmatched = build([chunk(0, POO), chunk(1, lst)], {})
    mat = "informatique/s2/ue-tc-8/programmation-orientee-objet-c"
    assert unmatched == []
    assert set(data.nodes["Matiere"]) == {mat}
    assert ("CONTIENT_UE", "Semestre", "informatique/s2", "UE", "informatique/s2/ue-tc-8") in data.rels
    assert ("MENTIONNE", "Passage", 0, "Matiere", mat) in data.rels
    assert ("MENTIONNE", "Passage", 1, "Matiere", mat) in data.rels
    assert ("EXTRAIT_DE", "Passage", 1, "Document", "PE_Informatique_Janvier_2026.pdf") in data.rels


def test_build_panier_becomes_an_option():
    text = POO.replace("UE TC.8 (coefficient UE : 6)", "UE* ISI6.Panier SI")
    data, _ = build([chunk(0, text)], {})
    assert data.nodes["Option"] == {"informatique/s2/panier-si": {"nom": "Panier SI", "type": "panier"}}
    assert ("CONTIENT_UE", "Option", "informatique/s2/panier-si", "UE", "informatique/s2/ue-isi6-panier-si") \
        in data.rels


def test_build_same_course_twice_is_an_error():
    with pytest.raises(ValueError, match="already exists"):
        build([chunk(0, POO), chunk(1, POO)], {})


def test_build_version_mapping_separates_the_two_infotroniques_plans():
    text = POO.replace("INFORMATIQUE", "GENIE DES SYSTEMES INFOTRONIQUES")
    data, _ = build([chunk(0, text, "PE_GSInfotroniques.pdf", 5), chunk(1, text, "PE_GSInfotroniques.pdf", 6)], {})
    assert set(data.nodes["Semestre"]) == {"infotroniques/s2@au-24-25", "infotroniques/s2@au-25-26"}
    assert data.nodes["Semestre"]["infotroniques/s2@au-25-26"]["applique_pour"] == "AU 25-26"


def test_build_drops_the_unreliable_ue_name():
    text = POO.replace("INFORMATIQUE", "MECATRONIQUE").replace(
        "UE TC.8 (coefficient UE : 6)", "UE 3.6* (Systèmes de transmission)")
    data, _ = build([chunk(0, text, "PE_Mecatronique.pdf", 5)], {})
    assert data.nodes["UE"]["mecatronique/s2/ue-3-6"] == {"code": "UE 3.6*", "nom": None, "coefficient": None}


# ------------------------------------------------------------------- the real chunks.json

@needs_chunks
def test_every_course_chunk_parses():
    chunks, _ = read_sources()
    courses = [c for c in chunks if "Matière :" in c["text"]]
    assert len(courses) == 341
    assert all(parse_course(c["text"]) is not None for c in courses)


@needs_chunks
def test_real_data_counts():
    data, unmatched = build(*read_sources())
    assert unmatched == []
    counts = {label: len(nodes) for label, nodes in data.nodes.items()}
    assert counts == {"Filiere": 4, "Semestre": 21, "Option": 6, "UE": 128, "Matiere": 341,
                      "Document": 12, "Passage": 503}

"""Load the study plans into Neo4j as a knowledge graph.

Source: chunks.json (written by chunk_documents.py) and documents_status.json. The extraction code is not touched:
the course chunks are sentences written by table_chunks.study_plan_chunks() in a fixed format, and this script
reads them back with a regular expression.

Schema (see the README):
    (Filiere)-[:A_SEMESTRE]->(Semestre)-[:CONTIENT_UE]->(UE)-[:CONTIENT]->(Matiere)
    (Semestre)-[:A_OPTION]->(Option)-[:CONTIENT_UE]->(UE)        UEs of a GSIL option or an Informatique panier
    (Passage)-[:EXTRAIT_DE]->(Document)
    (Passage)-[:MENTIONNE]->(Matiere)

Every node has a stable `id` (a readable path such as "informatique/s2/ue-tc-8"; for a Passage, the chunk id).
Loading uses MERGE, so running the script twice gives the same graph.

Usage (Neo4j running, NEO4J_PASSWORD in .env):
    python -m kg.load_graph            # load / update, then print the counts
    python -m kg.load_graph --reset    # delete EVERYTHING in the database first, then load
"""
import argparse
import json
import os
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHUNKS_FILE = ROOT / "chunks.json"
STATUS_FILE = ROOT / "documents_status.json"

# Short ids for the programs (the name as written in the PDFs -> id). An unknown program gets a slug of its name.
FILIERE_IDS = {
    "INFORMATIQUE": "informatique",
    "GENIE DES SYSTEMES INDUSTRIELS ET LOGISTIQUES": "gsil",
    "GENIE DES SYSTEMES INFOTRONIQUES": "infotroniques",
    "MECATRONIQUE": "mecatronique",
}

# Two versions of the same semester in one PDF. The chunk text does not say which version, only the page does.
# PE_GSInfotroniques.pdf, page 5: "Plan d'étude de la troisième année (appliqué pour AU 24-25)"
#                        page 6: "Plan d'étude de la troisième année (appliqué pour AU 25-26)"
VERSIONS = {
    ("PE_GSInfotroniques.pdf", 5): "AU 24-25",
    ("PE_GSInfotroniques.pdf", 6): "AU 25-26",
}

# UE names known to be wrong in chunks.json: the name is not loaded (known gap, see TODO.md).
# PE_Mecatronique.pdf page 5: UE 3.6* holds 4 optional sub-units (Systèmes de transmission, Commandes évoluées,
# Systèmes industriels, Electrotechnique avancée), but the extraction gives all 8 courses the first name.
UNRELIABLE_UE_NAMES = {("mecatronique", "UE 3.6*")}

# One course chunk, as written by table_chunks.study_plan_chunks().
COURSE = re.compile(
    r"^Plan d'études — Formation d'ingénieurs en (?P<filiere>[^—]+?)"
    r" — (?P<annee>\S+) année"
    r"(?: — Option : (?P<option>[^—]+?))?"
    r" — Semestre (?P<numero>\d+)(?: \((?P<validation>[^)]*)\))?"
    r" — (?:(?P<ue>UE[^(—]*?)(?: \((?P<ue_details>[^)]*)\))? — )?"
    r"Matière : (?P<nom>.+?)\. Volume horaire : (?P<heures>.*?)(?: ; total (?P<total>\S+) h)?\."
    r" Crédits/coefficient : (?P<credits>[^ ]*)\. Évaluation : (?P<evaluation>.+)\.$"
)
# One "list of courses" chunk (one per semester).
COURSE_LIST = re.compile(
    r"^Liste des matières — Formation d'ingénieurs en (?P<filiere>[^—]+?)"
    r" — (?P<annee>\S+) année"
    r"(?: — Option : (?P<option>[^—]+?))?"
    r" — Semestre (?P<numero>\d+) : (?P<noms>.+)\.$"
)
HOURS = re.compile(r"(C\.I|TD|Pr/TD|Projet|TP) (\S+) h")
HOUR_KEYS = {"C.I": "ci", "TD": "td", "Pr/TD": "pr_td", "Projet": "projet", "TP": "tp"}

LABELS = ["Filiere", "Semestre", "Option", "UE", "Matiere", "Document", "Passage"]


# ------------------------------------------------------------------- parsing (no Neo4j needed)

def slug(text):
    """'UE TC.8' -> 'ue-tc-8', 'Programmation Orientée Objet C++' -> 'programmation-orientee-objet-c'."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def number(text):
    """'22,5' or '22.5' -> 22.5; '' -> None. A footnote mark ('30*') is dropped: the number is the same."""
    text = (text or "").strip().rstrip("*")
    if not text:
        return None
    return float(text.replace(",", "."))


def parse_course(text):
    """The fields of a course chunk as a dict, or None if the text is not a course chunk."""
    m = COURSE.match(text)
    if not m:
        return None
    d = m.groupdict()
    ue_name, ue_coef = d["ue_details"], None
    if d["ue_details"]:
        details = re.match(r"(?:(.*), )?coefficient UE : (\S+)$", d["ue_details"])
        if details:
            ue_name, ue_coef = details.group(1), number(details.group(2))
    hours = {key: None for key in HOUR_KEYS.values()}
    for label, value in HOURS.findall(d["heures"]):
        hours[HOUR_KEYS[label]] = number(value)
    return {
        "filiere": d["filiere"].strip(),
        "annee": d["annee"],
        "option": d["option"],
        "numero": int(d["numero"]),
        "validation": d["validation"],
        "ue": d["ue"].strip() if d["ue"] else None,
        "ue_nom": ue_name,
        "ue_coefficient": ue_coef,
        "nom": d["nom"],
        **hours,
        "total": number(d["total"]),
        "credits_coefficient": number(d["credits"]),
        "evaluation": d["evaluation"] if d["evaluation"] != "non précisée" else None,
    }


def parse_course_list(text):
    """{filiere, option, numero, noms} for a 'Liste des matières' chunk, or None."""
    m = COURSE_LIST.match(text)
    if not m:
        return None
    return {"filiere": m["filiere"].strip(), "option": m["option"], "numero": int(m["numero"]),
            "noms": m["noms"].split("; ")}


class GraphData:
    """Nodes and relations to load, built in memory: {label: {id: properties}} and a set of relations."""

    def __init__(self):
        self.nodes = {label: {} for label in LABELS}
        self.rels = set()   # (type, from_label, from_id, to_label, to_id)

    def node(self, label, node_id, **props):
        """Add a node. The same id twice must have the same properties, otherwise the data is inconsistent."""
        old = self.nodes[label].get(node_id)
        if old is not None and old != props:
            raise ValueError(f"{label} {node_id}: two different versions {old} != {props}")
        self.nodes[label][node_id] = props
        return node_id

    def rel(self, rel_type, from_label, from_id, to_label, to_id):
        self.rels.add((rel_type, from_label, from_id, to_label, to_id))


def build(chunks, documents):
    """Build the GraphData from the chunks (chunks.json) and the document info (documents_status.json).
    Returns (data, unmatched): unmatched = names of a course list chunk with no Matiere (should be empty)."""
    data = GraphData()
    by_semester = {}    # (filiere id, semester number, option of the PDF heading, course name) -> [Matiere ids]

    for chunk in chunks:
        source = chunk["source"]
        info = documents.get(source, {})
        data.node("Document", source, titre=info.get("titre"), status=info.get("status", chunk["status"]),
                  annee_scolaire=info.get("annee_scolaire"))
        data.node("Passage", chunk["id"], page=chunk["page"], text=chunk["text"], status=chunk["status"])
        data.rel("EXTRAIT_DE", "Passage", chunk["id"], "Document", source)

        c = parse_course(chunk["text"])
        if c is None:
            continue
        if c["ue"] is None:
            raise ValueError(f"chunk {chunk['id']}: course without UE, the schema needs one")
        fil = data.node("Filiere", FILIERE_IDS.get(c["filiere"], slug(c["filiere"])),
                        nom=c["filiere"], document=source)

        version = VERSIONS.get((source, chunk["page"]))
        sem = f"{fil}/s{c['numero']}" + (f"@{slug(version)}" if version else "")
        data.node("Semestre", sem, numero=c["numero"], annee=c["annee"], validation=c["validation"],
                  applique_pour=version)
        data.rel("A_SEMESTRE", "Filiere", fil, "Semestre", sem)

        ue = f"{sem}/{slug(c['ue'])}"
        ue_name = None if (fil, c["ue"]) in UNRELIABLE_UE_NAMES else c["ue_nom"]
        data.node("UE", ue, code=c["ue"], nom=ue_name, coefficient=c["ue_coefficient"])

        # option of the PDF heading (GSIL) or panier written in the UE code (Informatique: "UE* ISI6.Panier SI")
        panier = re.search(r"Panier (\S+)", c["ue"])
        option = (c["option"], "option") if c["option"] else (f"Panier {panier[1]}", "panier") if panier else None
        if option:
            opt = data.node("Option", f"{sem}/{slug(option[0])}", nom=option[0], type=option[1])
            data.rel("A_OPTION", "Semestre", sem, "Option", opt)
            data.rel("CONTIENT_UE", "Option", opt, "UE", ue)
        else:
            data.rel("CONTIENT_UE", "Semestre", sem, "UE", ue)

        mat = f"{ue}/{slug(c['nom'])}"
        if mat in data.nodes["Matiere"]:
            raise ValueError(f"chunk {chunk['id']}: Matiere {mat} already exists (same course twice)")
        data.node("Matiere", mat, nom=c["nom"], ci=c["ci"], td=c["td"], pr_td=c["pr_td"], projet=c["projet"],
                  tp=c["tp"], total=c["total"], credits_coefficient=c["credits_coefficient"],
                  evaluation=c["evaluation"])
        data.rel("CONTIENT", "UE", ue, "Matiere", mat)
        data.rel("MENTIONNE", "Passage", chunk["id"], "Matiere", mat)
        by_semester.setdefault((fil, c["numero"], c["option"], c["nom"]), []).append(mat)

    # second pass: the "Liste des matières" chunks mention the courses of their semester (exact name only)
    unmatched = []
    for chunk in chunks:
        lst = parse_course_list(chunk["text"])
        if lst is None:
            continue
        fil = FILIERE_IDS.get(lst["filiere"], slug(lst["filiere"]))
        for name in lst["noms"]:
            matieres = by_semester.get((fil, lst["numero"], lst["option"], name))
            if not matieres:
                unmatched.append(name)
            for mat in matieres or []:
                data.rel("MENTIONNE", "Passage", chunk["id"], "Matiere", mat)
    return data, unmatched


def read_sources(chunks_file=CHUNKS_FILE, status_file=STATUS_FILE):
    """(chunks, {file name: document info}) read from the project files."""
    chunks = json.loads(chunks_file.read_text(encoding="utf-8"))
    documents = json.loads(status_file.read_text(encoding="utf-8")).get("documents", {})
    return chunks, documents


# ------------------------------------------------------------------- Neo4j

def connect():
    """A Neo4j driver from NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD (.env is read by config.py)."""
    import config  # noqa: F401  (loads .env into os.environ)
    from neo4j import GraphDatabase

    password = os.environ.get("NEO4J_PASSWORD")
    if not password:
        raise SystemExit("NEO4J_PASSWORD is not set: add it to .env (see .env.example)")
    driver = GraphDatabase.driver(os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
                                  auth=(os.environ.get("NEO4J_USER", "neo4j"), password))
    driver.verify_connectivity()
    return driver


def create_schema(session):
    """One uniqueness constraint on `id` per label (it also creates the index used by MERGE), and an index on
    Matiere.nom to find a course by name across programs. IF NOT EXISTS: safe to run again."""
    for label in LABELS:
        session.run(f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE")
    session.run("CREATE INDEX matiere_nom IF NOT EXISTS FOR (m:Matiere) ON (m.nom)")


def load(driver, data, reset=False):
    """Write the nodes, then the relations, with MERGE (idempotent). Labels and relation types come from this
    file, never from user input: Cypher cannot take them as parameters, so they are put in the query text."""
    with driver.session() as session:
        if reset:
            session.run("MATCH (n) DETACH DELETE n")
        create_schema(session)
        for label, by_id in data.nodes.items():
            rows = [{"id": node_id, "props": props} for node_id, props in by_id.items()]
            # SET n += props: a None value removes the property, so a blank cell is never stored as a value
            session.run(f"UNWIND $rows AS row MERGE (n:{label} {{id: row.id}}) SET n += row.props", rows=rows)
        groups = {}
        for rel_type, from_label, from_id, to_label, to_id in data.rels:
            groups.setdefault((rel_type, from_label, to_label), []).append({"a": from_id, "b": to_id})
        for (rel_type, from_label, to_label), rows in sorted(groups.items()):
            session.run(f"UNWIND $rows AS row MATCH (a:{from_label} {{id: row.a}}) MATCH (b:{to_label} {{id: row.b}}) "
                        f"MERGE (a)-[:{rel_type}]->(b)", rows=rows)


def counts(driver):
    """({label: number of nodes}, {relation type: number of relations}) read from the database."""
    with driver.session() as session:
        nodes = {r["label"]: r["n"] for r in session.run(
            "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS n ORDER BY label")}
        rels = {r["type"]: r["n"] for r in session.run(
            "MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n ORDER BY type")}
    return nodes, rels


def main():
    parser = argparse.ArgumentParser(description="Load the study plans into Neo4j.")
    parser.add_argument("--reset", action="store_true", help="delete everything in the database first")
    args = parser.parse_args()

    data, unmatched = build(*read_sources())
    if unmatched:
        print(f"WARNING  {len(unmatched)} names of 'Liste des matières' chunks match no course: {unmatched}")
    driver = connect()
    try:
        load(driver, data, reset=args.reset)
        nodes, rels = counts(driver)
    finally:
        driver.close()
    print("Nodes:")
    for label, n in nodes.items():
        print(f"  {label:<10} {n}")
    print("Relations:")
    for rel_type, n in rels.items():
        print(f"  {rel_type:<12} {n}")


if __name__ == "__main__":
    main()

"""MCP server: the study-plan knowledge graph (Neo4j) and the existing document search, as 4 tools.

    list_courses(filiere, semestre, option=None)   courses of one semester of one program
    get_course_info(matiere)                       hours, credits, evaluation, UE... of a course (all programs)
    get_ue(matiere)                                the UE that contains a course, with the other courses of the UE
    search_documents(question, k=None)             the existing retriever (build_prompt.retrieve); the agent also
                                                   sends the student's own question (student_question), used by the
                                                   archive filter and to choose k like the RAG

Every result is a small JSON object that carries its source ids: graph node ids ("informatique/s2/ue-tc-8/...")
and passage ids (= chunk ids of chunks.json). A wrong input or an unreachable Neo4j gives {"error": "..."}, never an
exception, so the agent can read the message and try something else.

Run (stdio transport, the way an MCP client starts it):  python -m mcp_server.server
"""
import contextlib
import difflib
import sys
from typing import Optional

from mcp.server.mcpserver import MCPServer
from neo4j.exceptions import AuthError, ServiceUnavailable, SessionExpired

from kg.load_graph import connect, slug

mcp = MCPServer(
    "enicarthage-graphrag",
    instructions="Plans d'études de l'ENICarthage (graphe Neo4j) et recherche dans les documents officiels. "
                 "Chaque résultat contient les identifiants de ses sources.",
)

MAX_MATCHES = 10          # courses returned by name, at most
MAX_K = 25                # passages returned by search_documents, at most (the RAG's TOP_K_ENUM)
# words that do not identify a program ("génie informatique" -> "informatique")
FILIERE_STOP_WORDS = {"genie", "des", "systemes", "systeme", "filiere", "formation", "ingenieur", "ingenieurs",
                      "en", "de", "la", "le", "et"}

_driver = None


class GraphUnavailable(Exception):
    """Neo4j cannot be reached (not started, wrong password...)."""


def run_query(query, **params):
    """Rows of a Cypher query as dicts. The driver is created on first use and kept."""
    global _driver
    try:
        if _driver is None:
            _driver = connect()
        with _driver.session() as session:
            return session.run(query, **params).data()
    except SystemExit as e:                     # connect(): NEO4J_PASSWORD missing
        raise GraphUnavailable(str(e)) from e
    except (ServiceUnavailable, SessionExpired, AuthError) as e:
        _driver = None                          # try to reconnect next time
        raise GraphUnavailable(f"{type(e).__name__}: {e}") from e
    # any other error (a Cypher mistake) is a bug: it is raised, and the MCP client receives it as a tool error


def error(message, **extra):
    return {"error": message, **extra}


def guarded(function, *args):
    """Run a graph tool; an unreachable Neo4j becomes an error message instead of an exception."""
    try:
        return function(*args)
    except GraphUnavailable as e:
        return error(f"Le graphe Neo4j n'est pas joignable ({e}).")


# ------------------------------------------------------------------- lookups shared by the tools

def find_filiere(text):
    """(filiere row, None) or (None, error). Accepts the id ("gsil"), the name, or words of it ("génie informatique",
    "logistique"): every meaningful word must start a word of the program's name or id."""
    rows = run_query("MATCH (f:Filiere) RETURN f.id AS id, f.nom AS nom ORDER BY id")
    wanted = slug(text or "")
    words = [w for w in wanted.split("-") if len(w) > 2 and w not in FILIERE_STOP_WORDS]
    hits = [r for r in rows if wanted == r["id"]]
    if not hits and words:
        hits = [r for r in rows
                if all(any(name_word.startswith(w) for name_word in slug(r["nom"]).split("-") + [r["id"]])
                       for w in words)]
    available = [{"id": r["id"], "nom": r["nom"]} for r in rows]
    if not hits:
        return None, error(f"Filière inconnue : « {text} ».", filieres_disponibles=available)
    if len(hits) > 1:
        return None, error(f"« {text} » correspond à plusieurs filières, précisez.",
                           candidates=[{"id": r["id"], "nom": r["nom"]} for r in hits])
    return hits[0], None


def find_matieres(name):
    """(Matiere ids, suggestions). Exact name first (uses the Matiere.nom index), then the same name without
    accents or case, then names containing the text."""
    exact = run_query("MATCH (m:Matiere {nom: $nom}) RETURN m.id AS id", nom=name)
    if exact:
        return [r["id"] for r in exact], []
    rows = run_query("MATCH (m:Matiere) RETURN m.id AS id, m.nom AS nom")
    wanted = slug(name or "")
    if not wanted:
        return [], []
    same = [r["id"] for r in rows if slug(r["nom"]) == wanted]
    if same:
        return same, []
    contains = [r["id"] for r in rows if wanted in slug(r["nom"])]
    if contains:
        return contains, []
    names = sorted({r["nom"] for r in rows})
    by_slug = {slug(n): n for n in names}
    close = difflib.get_close_matches(wanted, list(by_slug), n=5, cutoff=0.6)
    return [], [by_slug[s] for s in close]


# The UEs of a semester hang directly under it, or under one of its options: 1 or 2 hops.
# WHERE_CLAUSE is replaced by a condition written in this file (never by user input, which goes in parameters).
COURSE_CONTEXT = """
MATCH (f:Filiere)-[:A_SEMESTRE]->(s:Semestre)-[:CONTIENT_UE|A_OPTION*1..2]->(u:UE)-[:CONTIENT]->(m:Matiere)
WHERE WHERE_CLAUSE
OPTIONAL MATCH (s)-[:A_OPTION]->(o:Option)-[:CONTIENT_UE]->(u)
OPTIONAL MATCH (p:Passage)-[:MENTIONNE]->(m)
RETURN f.id AS filiere_id, f.nom AS filiere_nom, s.id AS semestre_id, s.numero AS numero,
       s.applique_pour AS applique_pour, u.id AS ue_id, u.code AS ue_code, u.nom AS ue_nom,
       u.coefficient AS ue_coefficient, o.id AS option_id, o.nom AS option_nom, o.type AS option_type,
       m {.*} AS m, collect(DISTINCT p.id) AS passage_ids
ORDER BY m.id
"""


def course_rows(condition, **params):
    """One row per course matching the condition, with its program, semester, UE, option and passages."""
    return run_query(COURSE_CONTEXT.replace("WHERE_CLAUSE", condition), **params)


def not_found_matiere(name, suggestions):
    return error(f"Aucune matière ne correspond à « {name} ».", suggestions=suggestions)


# ------------------------------------------------------------------- tools

@mcp.tool()
def list_courses(filiere: str, semestre: int, option: Optional[str] = None) -> dict:
    """Liste les matières d'un semestre (1 à 5) d'une filière, avec leur UE, leur option ou panier, leurs
    crédits/coefficient et leur volume horaire total. `option` (facultatif) garde le tronc commun et les UE de
    cette option ou de ce panier (ex. "Logistique", "Panier SI"). Retourne les identifiants des nœuds et des
    passages sources."""
    return guarded(_list_courses, filiere, semestre, option)


def _list_courses(filiere, semestre, option):
    fil, err = find_filiere(filiere)
    if err:
        return err
    rows = course_rows("f.id = $fid AND s.numero = $n", fid=fil["id"], n=semestre)
    if not rows:
        numbers = [r["n"] for r in run_query(
            "MATCH (:Filiere {id: $fid})-[:A_SEMESTRE]->(s:Semestre) RETURN DISTINCT s.numero AS n ORDER BY n",
            fid=fil["id"])]
        return error(f"Pas de semestre {semestre} pour la filière {fil['nom']} dans le graphe.",
                     semestres_disponibles=numbers)
    if option:
        options = sorted({r["option_nom"] for r in rows if r["option_nom"]})
        wanted = slug(option)
        chosen = [o for o in options if wanted in slug(o)]
        if not chosen:
            return error(f"Pas d'option ou de panier « {option} » au semestre {semestre} de {fil['nom']}.",
                         options_disponibles=options)
        rows = [r for r in rows if r["option_nom"] is None or r["option_nom"] in chosen]

    versions = {}
    for r in rows:
        version = versions.setdefault(r["semestre_id"], {"id": r["semestre_id"], "applique_pour": r["applique_pour"],
                                                         "matieres": []})
        version["matieres"].append({
            "id": r["m"]["id"], "nom": r["m"]["nom"], "ue": r["ue_code"], "ue_id": r["ue_id"],
            "option": r["option_nom"], "credits_coefficient": r["m"].get("credits_coefficient"),
            "volume_horaire_total": r["m"].get("total"), "passage_ids": sorted(r["passage_ids"]),
        })
    return {"filiere": {"id": fil["id"], "nom": fil["nom"]}, "semestre": semestre, "option": option,
            "versions": list(versions.values()), "nombre_de_matieres": len(rows)}


@mcp.tool()
def get_course_info(matiere: str) -> dict:
    """Informations d'une matière à partir de son nom : filière, semestre, UE, option, volume horaire (C.I, TD,
    Pr/TD, Projet, TP, total), crédits/coefficient de la matière (credits_coefficient : c'est le coefficient de la
    matière) et mode d'évaluation. Si plusieurs filières ont une matière de ce
    nom, toutes sont retournées avec leurs identifiants."""
    return guarded(_get_course_info, matiere)


def _get_course_info(matiere):
    ids, suggestions = find_matieres(matiere)
    if not ids:
        return not_found_matiere(matiere, suggestions)
    rows = course_rows("m.id IN $ids", ids=ids[:MAX_MATCHES])
    matches = []
    for r in rows:
        m = r["m"]
        matches.append({
            "id": m["id"], "nom": m["nom"],
            "filiere": {"id": r["filiere_id"], "nom": r["filiere_nom"]},
            "semestre": {"id": r["semestre_id"], "numero": r["numero"], "applique_pour": r["applique_pour"]},
            "ue": {"id": r["ue_id"], "code": r["ue_code"], "nom": r["ue_nom"]},
            "option": {"id": r["option_id"], "nom": r["option_nom"]} if r["option_id"] else None,
            "volume_horaire": {k: m.get(k) for k in ("ci", "td", "pr_td", "projet", "tp", "total")},
            "credits_coefficient": m.get("credits_coefficient"), "evaluation": m.get("evaluation"),
            "passage_ids": sorted(r["passage_ids"]),
        })
    return {"recherche": matiere, "matches": matches, "nombre": len(ids), "tronque": len(ids) > MAX_MATCHES}


@mcp.tool()
def get_ue(matiere: str) -> dict:
    """L'unité d'enseignement (UE) qui contient une matière : code, nom et coefficient de l'UE entière
    (coefficient_ue, quand le plan d'études les donne), filière, semestre, option, et toutes les matières de cette UE
    avec leur propre crédits/coefficient (credits_coefficient). Le coefficient d'une matière est son
    credits_coefficient, pas le coefficient_ue."""
    return guarded(_get_ue, matiere)


def _get_ue(matiere):
    ids, suggestions = find_matieres(matiere)
    if not ids:
        return not_found_matiere(matiere, suggestions)
    rows = run_query("""
        MATCH (f:Filiere)-[:A_SEMESTRE]->(s:Semestre)-[:CONTIENT_UE|A_OPTION*1..2]->(u:UE)-[:CONTIENT]->(m:Matiere)
        WHERE m.id IN $ids
        OPTIONAL MATCH (s)-[:A_OPTION]->(o:Option)-[:CONTIENT_UE]->(u)
        MATCH (u)-[:CONTIENT]->(other:Matiere)
        RETURN DISTINCT u {.*} AS ue, f.id AS filiere_id, f.nom AS filiere_nom, s.id AS semestre_id,
               s.numero AS numero, o.nom AS option_nom, collect(DISTINCT m.id) AS matched,
               collect(DISTINCT other {.id, .nom, .credits_coefficient}) AS matieres
        ORDER BY ue.id""", ids=ids[:MAX_MATCHES])
    ues = [{"id": r["ue"]["id"], "code": r["ue"]["code"], "nom": r["ue"].get("nom"),
            # named apart from the courses' credits_coefficient: the model once gave this UE value for a course
            "coefficient_ue": r["ue"].get("coefficient"),
            "filiere": {"id": r["filiere_id"], "nom": r["filiere_nom"]},
            "semestre": {"id": r["semestre_id"], "numero": r["numero"]}, "option": r["option_nom"],
            "matiere_trouvee": r["matched"], "matieres": sorted(r["matieres"], key=lambda x: x["id"])}
           for r in rows]
    return {"recherche": matiere, "ues": ues}


@mcp.tool()
def search_documents(question: str, k: Optional[int] = None, student_question: Optional[str] = None) -> dict:
    """Recherche dans les documents officiels de l'ENICarthage (plans d'études, calendrier, guide de l'élève,
    formulaires de stage, plaquette archivée). Retourne les passages les plus proches de la question, avec leur
    identifiant (passage_id), leur document et leur page. k (1 à 25) : par défaut, comme l'assistant RAG, 8 passages,
    ou 25 pour une question qui demande une liste complète."""
    original = student_question or question
    if not (question or "").strip():
        return error("La question est vide.")
    bp = retriever()
    if k is None:
        k = bp.top_k_for(original)
    if not 1 <= k <= MAX_K:
        return error(f"k doit être entre 1 et {MAX_K} (reçu : {k}).")
    # Archived documents are searched only when the student asks about the past. The student's own question decides,
    # not only the agent's rewording: "En 2017, quelles entreprises..." became "... stagiaires 2017", which loses the
    # "en 2017" that the archive filter looks for.
    include_archive = bp.wants_archive(question) or bp.wants_archive(original)
    passages = bp.retrieve(question, k=k, include_archive=include_archive)
    return {"question": question, "passages": [
        {"passage_id": c["id"], "source": c["source"], "page": c["page"], "status": c["status"], "text": c["text"]}
        for c in passages]}


def retriever():
    """The existing retriever (build_prompt), imported on first use: it loads the embedding model and the
    embeddings. Anything it prints goes to stderr, because stdout carries the MCP messages."""
    if "build_prompt" not in sys.modules:
        with contextlib.redirect_stdout(sys.stderr):
            import build_prompt  # noqa: F401
    return sys.modules["build_prompt"]


if __name__ == "__main__":
    mcp.run("stdio")

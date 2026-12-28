"""Draw the README pictures of the knowledge graph from the real Neo4j data (networkx + matplotlib).

    docs/graph.png         a readable subgraph: Informatique -> semester 5 -> one panier and one tronc-commun UE ->
                           a few courses -> the passages that mention one course -> their document
    docs/graph_schema.png  the schema: node labels and relation types

Usage (Neo4j running and loaded):  python docs/make_graph_images.py
"""
import sys
from pathlib import Path

import matplotlib
import networkx as nx

matplotlib.use("Agg")                     # no window: write the files only
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from mcp_server.server import run_query  # noqa: E402

OUT = Path(__file__).parent
COLORS = {"Filiere": "#4C72B0", "Semestre": "#55A868", "Option": "#C44E52", "UE": "#8172B2", "Matiere": "#CCB974",
          "Passage": "#64B5CD", "Document": "#8C8C8C"}
LEVEL = {"Filiere": 0, "Semestre": 1, "Option": 2, "UE": 3, "Matiere": 4, "Passage": 5, "Document": 6}

SEMESTER = "informatique/s5"
PANIER = "informatique/s5/panier-si"
TRONC_COMMUN_UE = "informatique/s5/ue-isi-2"
COURSES_PER_UE = 3
COURSE_WITH_PASSAGES = "informatique/s5/ue-isi6-panier-si/big-data"


def short(text, width=26):
    text = str(text)
    return text if len(text) <= width else text[:width - 1] + "…"


def subgraph():
    """(networkx DiGraph, {node id: label}) of the chosen part of the real graph."""
    g = nx.DiGraph()

    def add(node_id, label, name):
        g.add_node(node_id, label=label, text=f"{label}\n{short(name)}")

    def link(a, b, rel):
        g.add_edge(a, b, rel=rel)

    [sem] = run_query("MATCH (f:Filiere)-[:A_SEMESTRE]->(s:Semestre {id: $sid}) RETURN f.id AS f, f.nom AS fn, "
                      "s.numero AS n", sid=SEMESTER)
    add(sem["f"], "Filiere", sem["fn"])
    add(SEMESTER, "Semestre", f"Semestre {sem['n']}")
    link(sem["f"], SEMESTER, "A_SEMESTRE")

    [opt] = run_query("MATCH (o:Option {id: $oid}) RETURN o.nom AS nom", oid=PANIER)
    add(PANIER, "Option", opt["nom"])
    link(SEMESTER, PANIER, "A_OPTION")

    rows = run_query("MATCH (o:Option {id: $oid})-[:CONTIENT_UE]->(u:UE)-[:CONTIENT]->(m:Matiere) "
                     "RETURN u.id AS u, u.code AS code, m.id AS mid, m.nom AS nom ORDER BY mid = $keep DESC, nom",
                     oid=PANIER, keep=COURSE_WITH_PASSAGES)
    rows += run_query("MATCH (u:UE {id: $uid})-[:CONTIENT]->(m:Matiere) RETURN u.id AS u, u.code AS code, "
                      "m.id AS mid, m.nom AS nom ORDER BY nom", uid=TRONC_COMMUN_UE)
    per_ue = {}
    for r in rows:
        if per_ue.setdefault(r["u"], 0) >= COURSES_PER_UE:
            continue
        per_ue[r["u"]] += 1
        add(r["u"], "UE", r["code"])
        add(r["mid"], "Matiere", r["nom"])
        link(r["u"], r["mid"], "CONTIENT")
    for ue in per_ue:
        link(PANIER if ue != TRONC_COMMUN_UE else SEMESTER, ue, "CONTIENT_UE")

    for r in run_query("MATCH (p:Passage)-[:MENTIONNE]->(:Matiere {id: $mid}) MATCH (p)-[:EXTRAIT_DE]->(d:Document) "
                       "RETURN p.id AS p, p.page AS page, d.id AS d, d.titre AS titre ORDER BY p",
                       mid=COURSE_WITH_PASSAGES):
        add(f"passage:{r['p']}", "Passage", f"passage {r['p']} (page {r['page']})")
        add(r["d"], "Document", r["titre"] or r["d"])
        link(f"passage:{r['p']}", COURSE_WITH_PASSAGES, "MENTIONNE")
        link(f"passage:{r['p']}", r["d"], "EXTRAIT_DE")
    return g


def layered_positions(g):
    """x = the node's level (program on the left, document on the right), y = spread inside the level."""
    levels = {}
    for node, data in g.nodes(data=True):
        levels.setdefault(LEVEL[data["label"]], []).append(node)
    pos = {}
    for level, nodes in levels.items():
        for i, node in enumerate(sorted(nodes)):
            pos[node] = (level, (len(nodes) - 1) / 2 - i)
    # the option sits lower, so the edge Semestre -> tronc-commun UE does not cross it
    for node, data in g.nodes(data=True):
        if data["label"] == "Option":
            pos[node] = (pos[node][0], pos[node][1] - 1.2)
    return pos


def draw(g, pos, path, title, size, node_size, font_size):
    plt.figure(figsize=size)
    labels = nx.get_node_attributes(g, "label")
    nx.draw_networkx_nodes(g, pos, node_color=[COLORS[labels[n]] for n in g], node_size=node_size, alpha=0.9)
    nx.draw_networkx_labels(g, pos, labels=nx.get_node_attributes(g, "text"), font_size=font_size,
                            font_color="black")
    nx.draw_networkx_edges(g, pos, arrows=True, arrowsize=14, node_size=node_size, edge_color="#555555",
                           connectionstyle="arc3,rad=0.05")
    nx.draw_networkx_edge_labels(g, pos, edge_labels=nx.get_edge_attributes(g, "rel"), font_size=font_size - 1,
                                 font_color="#333333", bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.8})
    plt.title(title, fontsize=font_size + 4)
    plt.margins(0.12)                    # room for the circles at the edges
    plt.axis("off")
    plt.tight_layout()
    plt.savefig(path, dpi=130, bbox_inches="tight")
    plt.close()
    print(f"written {path} ({g.number_of_nodes()} nodes, {g.number_of_edges()} relations)")


def schema():
    g = nx.DiGraph()
    for label in LEVEL:
        g.add_node(label, label=label, text=label)
    for a, b, rel in [("Filiere", "Semestre", "A_SEMESTRE"), ("Semestre", "UE", "CONTIENT_UE"),
                      ("Semestre", "Option", "A_OPTION"), ("Option", "UE", "CONTIENT_UE"), ("UE", "Matiere", "CONTIENT"),
                      ("Passage", "Matiere", "MENTIONNE"), ("Passage", "Document", "EXTRAIT_DE")]:
        g.add_edge(a, b, rel=rel)
    pos = {"Filiere": (0, 0), "Semestre": (1, 0), "Option": (2, 0.8), "UE": (3, 0), "Matiere": (4, 0),
           "Passage": (5, 0.8), "Document": (6, 0)}
    return g, pos


def main():
    g = subgraph()
    draw(g, layered_positions(g), OUT / "graph.png",
         "Knowledge graph, real data: Informatique, semester 5 (one panier, one tronc-commun UE)",
         size=(22, 9), node_size=5200, font_size=8)
    s, pos = schema()
    counts = {r["label"]: r["n"] for r in run_query("MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n")}
    for node in s:
        s.nodes[node]["text"] = f"{node}\n({counts.get(node, 0)})"
    draw(s, pos, OUT / "graph_schema.png", "Schema: node labels (number of nodes) and relation types",
         size=(16, 4.5), node_size=4200, font_size=9)


if __name__ == "__main__":
    main()

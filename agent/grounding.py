"""Grounding check: is every source cited by an answer real, and does every cited number match its source?

Checks, for an answer that is not the refusal:
  1. ids      [node:<id>] must exist in Neo4j; [passage:<id>] must be one of the passages the tools returned.
  2. numbers  in each sentence, every number of hours ("45 h", "22,5 heures") and of credits/coefficient ("3 crédits",
              "coefficient : 6") must be a value of a source cited in that sentence (or, if the sentence cites
              nothing, on that line): hours and credits of a cited course, coefficient of a cited UE, or any number
              of a cited passage's text.
  3. at least one citation.
Numbers without a unit (in a table cell, a count of courses) are not checked: their meaning is unknown.

Every failure is logged (logger "agent.grounding" and one JSON line in logs/grounding_failures.jsonl).
"""
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path

from agent.graph_agent import CITATION

logger = logging.getLogger("agent.grounding")
FAILURE_LOG = Path(os.environ.get("GROUNDING_LOG", "logs/grounding_failures.jsonl"))

NUMBER = r"(\d+(?:[.,]\d+)?)"
HOURS = re.compile(rf"(?<![\w.,]){NUMBER}\s*(?:h|heures?)\b", re.I)
CREDITS = re.compile(rf"(?<![\w.,]){NUMBER}\s*crédits?\b"
                     rf"|(?:crédits?(?:\s*/\s*coefficients?)?|coefficients?(?:\s+UE)?)\s*(?:de|:|=|est de|vaut)?\s*"
                     rf"{NUMBER}", re.I)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
HOUR_FIELDS = ("ci", "td", "pr_td", "projet", "tp", "total")


def to_float(text):
    return float(text.replace(",", "."))


def numbers_in(text):
    return {to_float(n) for n in re.findall(NUMBER, text or "")}


def cited_numbers(sentence):
    """({hour values}, {credit/coefficient values}) written in one sentence."""
    hours = {to_float(m) for m in HOURS.findall(sentence)}
    credits = {to_float(a or b) for a, b in CREDITS.findall(sentence)}
    return hours, credits


def sentence_citations(sentence):
    return [(kind, int(v) if kind == "passage" and v.isdigit() else v) for kind, v in CITATION.findall(sentence)]


class GraphLookup:
    """Reads nodes and passage texts from Neo4j (the driver is created on first use)."""

    def __init__(self):
        self.driver = None

    def run(self, query, **params):
        if self.driver is None:
            from kg.load_graph import connect
            self.driver = connect()
        with self.driver.session() as session:
            return session.run(query, **params).data()

    def nodes(self, ids):
        """{id: {"label": ..., properties}} for the ids that exist (Passage nodes left out)."""
        rows = self.run("MATCH (n) WHERE n.id IN $ids AND NOT n:Passage "
                        "RETURN n.id AS id, labels(n)[0] AS label, properties(n) AS props", ids=list(ids))
        return {r["id"]: {"label": r["label"], **r["props"]} for r in rows}

    def passages(self, ids):
        rows = self.run("MATCH (p:Passage) WHERE p.id IN $ids RETURN p.id AS id, p.text AS text", ids=list(ids))
        return {r["id"]: r["text"] for r in rows}


class Checker:
    """checker(answer, node_ids, passages) -> result dict. node_ids: what the tools returned (not used to accept a node,
    which only has to exist in the graph); passages: {passage id: text or None} returned by the tools."""

    def __init__(self, lookup):
        self.lookup = lookup

    def __call__(self, answer, node_ids, passages):
        checks = []
        cited = sentence_citations(answer)
        node_ids_cited = sorted({v for k, v in cited if k == "node"})
        try:
            nodes = self.lookup.nodes(node_ids_cited) if node_ids_cited else {}
            missing_text = [v for k, v in cited if k == "passage" and v in passages and passages[v] is None]
            texts = {**passages, **(self.lookup.passages(missing_text) if missing_text else {})}
        except Exception as e:
            logger.exception("grounding lookup failed")
            return self.result(answer, [{"type": "lookup", "value": None, "ok": False,
                                          "reason": f"le graphe n'a pas pu être lu ({type(e).__name__})"}])

        if not cited:
            checks.append({"type": "citation", "value": None, "ok": False, "reason": "la réponse ne cite aucune source"})
        for kind, value in dict.fromkeys(cited):
            ok = value in nodes if kind == "node" else value in passages
            reason = None if ok else (f"[node:{value}] n'existe pas dans le graphe" if kind == "node" else
                                      f"[passage:{value}] ne fait pas partie des passages retournés par les outils")
            checks.append({"type": "id", "value": f"{kind}:{value}", "ok": ok, "reason": reason})

        for line in answer.splitlines():
            line_citations = sentence_citations(line)
            for sentence in SENTENCE_END.split(line):
                hours, credits = cited_numbers(sentence)
                if not hours and not credits:
                    continue
                sources = sentence_citations(sentence) or line_citations
                allowed_hours, allowed_credits = self.allowed(sources, nodes, texts)
                for unit, values, allowed in (("h", hours, allowed_hours), ("crédits", credits, allowed_credits)):
                    for v in sorted(values):
                        ok = bool(sources) and v in allowed
                        shown = f"{v:g} {unit}"
                        reason = None if ok else (f"« {shown} » n'a pas de source citée dans « {sentence.strip()} »"
                                                  if not sources else
                                                  f"« {shown} » ne correspond à aucune valeur des sources citées "
                                                  f"dans « {sentence.strip()} »")
                        checks.append({"type": "number", "value": shown, "ok": ok, "reason": reason})
        return self.result(answer, checks)

    @staticmethod
    def allowed(sources, nodes, texts):
        """Hour values and credit values that the cited sources contain."""
        hours, credits = set(), set()
        for kind, value in sources:
            if kind == "node" and value in nodes:
                n = nodes[value]
                hours |= {n[f] for f in HOUR_FIELDS if n.get(f) is not None}
                for f in ("credits_coefficient", "coefficient"):
                    if n.get(f) is not None:
                        credits.add(n[f])
            elif kind == "passage" and texts.get(value):
                found = numbers_in(texts[value])
                hours |= found
                credits |= found
        return hours, credits

    @staticmethod
    def result(answer, checks):
        failures = [c for c in checks if not c["ok"]]
        result = {"ok": not failures, "verified": sum(c["ok"] for c in checks), "total": len(checks),
                  "checks": checks, "failures": failures}
        if failures:
            log_failure(answer, failures)
        return result


def log_failure(answer, failures):
    logger.warning("grounding failed: %s", "; ".join(f["reason"] for f in failures))
    try:
        FAILURE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(FAILURE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"date": datetime.now().isoformat(timespec="seconds"), "answer": answer,
                                "failures": failures}, ensure_ascii=False) + "\n")
    except OSError:
        logger.exception("cannot write %s", FAILURE_LOG)

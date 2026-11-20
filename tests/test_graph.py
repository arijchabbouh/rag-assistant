"""graph.py must produce exactly what followup.ask_with_context produces: same answer, same cited chunks, and the
same prompts sent to Gemini in the same order. Real retrieval, fake Gemini."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
os.environ.setdefault("GEMINI_API_KEY", "test-key")

if not (ROOT / "chunks.json").exists() or not (ROOT / "embeddings.npy").exists():
    pytest.skip("chunks.json / embeddings.npy missing", allow_module_level=True)

import ask  # noqa: E402
import build_prompt  # noqa: E402
import followup  # noqa: E402
import graph  # noqa: E402

FORUM = "quand est le forum des entreprises"
DOWN = ask.GeminiUnavailable(ask.BUSY_MESSAGE)


def run_both(monkeypatch, replies, question=FORUM, previous=None):
    """Runs the old path and the graph with the same scripted Gemini replies; returns both results and prompts."""
    results = []
    for path in ("old", "graph"):
        prompts, queue = [], list(replies)

        def fake(prompt, temperature=None):
            prompts.append(prompt)
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        # ask_with_context calls followup.generate for the first answer and ask.generate for the retry
        monkeypatch.setattr(followup, "generate", fake)
        monkeypatch.setattr(ask, "generate", fake)
        try:
            out = (followup.ask_with_context(question, previous) if path == "old"
                   else graph.run(question, previous)[:2])
        except ask.GeminiUnavailable as e:
            out = ("GeminiUnavailable", e.user_message)
        results.append((out, prompts, queue))
    return results


SCENARIOS = {
    "answered": [f"Le forum a lieu le 17 novembre [1]. Voir aussi [99]."],
    "retry answers": [ask.REFUSAL, "Quand a lieu le forum des entreprises ?", "Le 17 novembre [2]."],
    "retry refuses again": [ask.REFUSAL, "Quand a lieu le forum des entreprises ?", ask.REFUSAL],
    "rewrite is the same question": [ask.REFUSAL, FORUM],
    "Gemini down during rewrite": [ask.REFUSAL, DOWN],
    "Gemini down during second answer": [ask.REFUSAL, "Quand a lieu le forum des entreprises ?", DOWN],
    "Gemini down for the first answer": [DOWN],
}


@pytest.mark.parametrize("name", SCENARIOS)
def test_graph_equals_ask_with_context(monkeypatch, name):
    (old, old_prompts, old_left), (new, new_prompts, new_left) = run_both(monkeypatch, SCENARIOS[name])
    assert new == old
    assert new_prompts == old_prompts           # same calls, same order, same text
    assert new_left == old_left == []           # every scripted reply was used


def test_follow_up_question(monkeypatch):
    (old, old_prompts, _), (new, new_prompts, _) = run_both(
        monkeypatch, ["La fête a lieu le 7 novembre [1][3]."],
        question="et la fête de remise des diplômes ?", previous=FORUM)
    assert new == old and new_prompts == old_prompts
    assert "peut-être la suite de la précédente" in new_prompts[0]


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_same_result_in_every_search_mode(monkeypatch, mode):
    monkeypatch.setattr(build_prompt, "SEARCH_MODE", mode)
    (old, old_prompts, _), (new, new_prompts, _) = run_both(
        monkeypatch, [ask.REFUSAL, "Quelles étaient les options en 2017 ?", "Trois spécialités [1]."],
        question="quelles étaient les anciennes options avant 2026")
    assert new == old and new_prompts == old_prompts


def test_corrected_query():
    assert graph.corrected_query("QUAND EST LE FORUM DES ENTREPRISES") == "quand est le forum des entreprises"
    assert graph.corrected_query("quand est le forum des entreprises") is None


def test_graph_shape():
    nodes = set(graph.GRAPH.get_graph().nodes)
    assert {"retrieve", "generate", "rephrase_and_retrieve", "finalize"} <= nodes

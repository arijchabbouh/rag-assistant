"""Hybrid search: tokenization, Reciprocal Rank Fusion, archives in hybrid mode."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)

if not (ROOT / "chunks.json").exists() or not (ROOT / "embeddings.npy").exists():
    pytest.skip("chunks.json / embeddings.npy missing", allow_module_level=True)

import build_prompt as bp  # noqa: E402
from huggingface_hub import try_to_load_from_cache  # noqa: E402

# the reranker (471 MB) is optional: its tests run only where the model is already downloaded
RERANKER_CACHED = isinstance(try_to_load_from_cache(bp.RERANK_MODEL, "config.json"), str)
needs_reranker = pytest.mark.skipif(not RERANKER_CACHED, reason=f"{bp.RERANK_MODEL} not downloaded")
MODES = ["semantic", "hybrid", pytest.param("hybrid+rerank", marks=needs_reranker)]


# ------------------------------------------------------------------ tokenization

@pytest.mark.parametrize("text, tokens", [
    ("Quelle est l'UE 2.2 du Génie ?", ["ue", "2.2", "genie"]),            # accents, function words, code kept
    ("Délai de dépôt", ["delai", "depot"]),
    ("ISI6.Panier SI", ["isi6.panier", "isi6", "panier", "si"]),           # code whole + its parts
    ("moyenne 10/20 en 26-27", ["moyenne", "10/20", "10", "20", "26-27", "26", "27"]),
    ("GSIL, coef 22,5", ["gsil", "coef", "22,5", "22"]),                   # "5" alone: one character, dropped
    ("When is the resit exam?", ["resit", "exam"]),                     # English function words too
    ("si le cours du Panier SI", ["cours", "panier", "si"]),              # "si" dropped, acronym "SI" kept
])
def test_tokenize(text, tokens):
    assert bp.tokenize(text) == tokens


# ------------------------------------------------------------------ Reciprocal Rank Fusion

def test_rrf_hand_example():
    # ranking A: chunk 2, then 0, then 1 ; ranking B: chunk 1, then 2 (chunk 0 absent)
    scores = bp.rrf([[2, 0, 1], [1, 2]], n=3, k=60)
    expected = {2: 1 / 61 + 1 / 62,    # 1st in A, 2nd in B
                1: 1 / 63 + 1 / 61,    # 3rd in A, 1st in B
                0: 1 / 62}             # 2nd in A only
    for i, value in expected.items():
        assert scores[i] == pytest.approx(value)
    assert list(scores.argsort()[::-1]) == [2, 1, 0]


def test_rrf_chunk_in_no_ranking_scores_zero():
    assert bp.rrf([[0], [0]], n=3)[2] == 0


# ------------------------------------------------------------------ archives and modes

QUESTION = "quelles sont les options en 3ème année informatique ?"


@pytest.mark.parametrize("mode", MODES)
def test_archives_go_last_unless_asked(mode):
    everything = bp.retrieve(QUESTION, len(bp.chunks), mode=mode)
    n_archived = int(bp.ARCHIVED.sum())
    assert n_archived > 0
    assert all(c["status"] == "archive" for c in everything[-n_archived:])
    assert not any(c["status"] == "archive" for c in everything[:-n_archived])


@pytest.mark.parametrize("mode", [
    "semantic",
    # Known regression (2026-11-19): "avant", "étaient", "anciennes" only say "in the past", but BM25 matches them
    # in the calendar; the brochure shares no word with the question ("spécialités", not "options"): rank 8 -> 10.
    pytest.param("hybrid", marks=pytest.mark.xfail(strict=True, reason="brochure at rank 10 in hybrid mode")),
    # Fixed 2026-11-20: the reranker put the brochure at rank 18 (it read "options" literally); for a question
    # about the past, hybrid+rerank now keeps the semantic order.
    pytest.param("hybrid+rerank", marks=needs_reranker),
])
def test_question_about_the_past_finds_the_archive(mode):
    top = bp.retrieve("quelles étaient les anciennes options avant 2026", mode=mode)
    assert any(c["source"].startswith("Plaquette_Dep_Informatique_2017") for c in top)


@pytest.mark.parametrize("mode", MODES[1:])
def test_hybrid_keeps_the_adaptive_k(mode):
    assert len(bp.retrieve("quelles sont toutes les dates du calendrier", mode=mode)) == bp.TOP_K_ENUM
    assert len(bp.retrieve("quand est le forum des entreprises", mode=mode)) == bp.TOP_K


@needs_reranker
def test_reranker_puts_the_forum_line_first():
    top = bp.retrieve("quand est le forum des entreprises", mode="hybrid+rerank")
    assert "Forum des entreprises" in top[0]["text"]


def test_default_mode_is_semantic_and_unknown_mode_is_refused():
    assert bp.DEFAULT_SEARCH_MODE == "semantic"
    with pytest.raises(ValueError):
        bp.retrieve("forum", mode="nope")


def test_rerank_mode_skips_the_reranker_for_a_question_about_the_past(monkeypatch):
    def must_not_run():
        raise AssertionError("the reranker must not run for a question about the past")
    monkeypatch.setattr(bp, "reranker", must_not_run)
    question = "quelles étaient les anciennes options avant 2026"
    assert bp.retrieve(question, mode="hybrid+rerank") == bp.retrieve(question, mode="semantic")

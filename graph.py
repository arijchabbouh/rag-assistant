"""The question-answering pipeline as a LangGraph StateGraph.

It produces exactly what followup.ask_with_context() produces (same answer, same cited chunks): every node CALLS
the existing functions (followup.select_chunks, build_prompt, ask.generate, ask.retry_question...), so the search
modes (SEARCH_MODE), the archive bypass of the reranker, the follow-up handling, the Gemini model fallback and
timeout all stay where they are.

    START -> retrieve -> generate --(answer)-------------------------------> finalize -> END
                            ^      \\--(refusal, not retried yet)--> rephrase_and_retrieve
                            |                                          |  (new question)   \\ (same question,
                            \\------------------------------------------/                    Gemini down)
                                                                                             -> finalize

Usage:  answer, sources, corrected_query = graph.run(question, previous)
"""
from typing import Any, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

import ask
import build_prompt
import followup


class RAGState(TypedDict, total=False):
    question: str
    previous: Optional[str]
    selected: list            # chunks given to the LLM for the current answer
    answer: Optional[str]     # None if Gemini was unavailable for the second try
    retried: bool             # the second try (rephrase + search again) has started
    sources: list             # chunks cited in the final answer
    corrected_query: Optional[str]
    # needed to give back exactly what ask_with_context gives back
    shown: str                # question text shown to the LLM (follow-up note, or rewrite + original question)
    first_answer: str         # the first refusal, kept if the second try does not help
    first_selected: list
    retry_question: Optional[str]


def corrected_query(question):
    """The question after the CAPS / accent / typo fixes, or None if nothing changed (shown by the API)."""
    corrected = build_prompt.correct(build_prompt.normalize(question))
    return corrected if corrected != question else None


# ------------------------------------------------------------------- nodes

def retrieve(state: RAGState) -> dict:
    selected, shown = followup.select_chunks(state["question"], state.get("previous"))
    return {"selected": selected, "shown": shown, "retried": False}


def generate(state: RAGState) -> dict:
    prompt = build_prompt.build_prompt(state["shown"], state["selected"])
    if not state.get("retried"):
        # first answer: same call as ask_with_context (followup.generate); GeminiUnavailable goes up to the caller
        return {"answer": followup.generate(prompt)}
    # second answer: same call as ask.retry_after_refusal, where Gemini being unavailable keeps the first refusal
    try:
        return {"answer": ask.generate(prompt)}
    except ask.GeminiUnavailable:
        return {"answer": None}


def rephrase_and_retrieve(state: RAGState) -> dict:
    keep = {"retried": True, "first_answer": state["answer"], "first_selected": state["selected"]}
    try:
        clear = ask.retry_question(state["question"], state.get("previous"))
    except ask.GeminiUnavailable:
        clear = None
    if clear is None:                       # same question after rewriting, or Gemini down: nothing to retry
        return {**keep, "retry_question": None}
    return {**keep, "retry_question": clear, "selected": ask.retrieve(clear),
            "shown": ask.retry_prompt_question(clear, state["question"])}


def finalize(state: RAGState) -> dict:
    answer, selected = state["answer"], state["selected"]
    if state.get("retried"):
        second_try_answered = (state.get("retry_question") is not None and answer is not None
                               and not ask.is_refusal(answer))
        if not second_try_answered:
            answer, selected = ask.keep_refusal(state["first_answer"]), state["first_selected"]
    return {"answer": answer, "selected": selected, "sources": ask.cited_sources(answer, selected),
            "corrected_query": corrected_query(state["question"])}


# ------------------------------------------------------------------- edges

def after_generate(state: RAGState) -> str:
    if not state.get("retried") and ask.is_refusal(state["answer"]):
        return "rephrase_and_retrieve"
    return "finalize"


def after_rephrase(state: RAGState) -> str:
    return "generate" if state.get("retry_question") is not None else "finalize"


def build_graph():
    g = StateGraph(RAGState)
    g.add_node("retrieve", retrieve)
    g.add_node("generate", generate)
    g.add_node("rephrase_and_retrieve", rephrase_and_retrieve)
    g.add_node("finalize", finalize)
    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "generate")
    g.add_conditional_edges("generate", after_generate, ["rephrase_and_retrieve", "finalize"])
    g.add_conditional_edges("rephrase_and_retrieve", after_rephrase, ["generate", "finalize"])
    g.add_edge("finalize", END)
    return g.compile()


GRAPH = build_graph()


def run(question, previous=None) -> tuple[str, list, Optional[str]]:
    """(answer, cited chunks, corrected query): the answer and chunks are those of followup.ask_with_context."""
    state: Any = GRAPH.invoke({"question": question, "previous": previous})
    return state["answer"], state["sources"], state["corrected_query"]

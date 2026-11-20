import re
from itertools import zip_longest

from ask import cited_sources, generate, retry_after_refusal
from build_prompt import retrieve, build_prompt, top_k_for

# beginnings that show the question continues the previous one ("et les DS ?", "pareil pour...")
FOLLOW_UP_STARTS = ("et ", "et,", "aussi", "pareil", "même chose", "meme chose", "mais ", "donc ")


def is_follow_up(question):
    """A follow-up is very short, or starts like one. If we are wrong, the merge below limits the damage."""
    q = question.strip().lower()
    words = re.findall(r"[^\W\d_]+", q)
    return q.startswith(FOLLOW_UP_STARTS) or len(words) <= 3


def merge(first, second, k):
    """Take chunks alternately from two rankings, without duplicates."""
    merged, seen = [], set()
    for a, b in zip_longest(first, second):
        for chunk in (a, b):
            if chunk is not None and chunk["id"] not in seen:
                seen.add(chunk["id"])
                merged.append(chunk)
    return merged[:k]


def select_chunks(question, previous=None):
    """The chunks given to the LLM and the question text shown to it. A short follow-up is searched both alone and
    with the previous question of the student. Returns (selected, shown)."""
    k = top_k_for(question)      # 8 normally, more for a "list them all" question
    if previous and is_follow_up(question):
        alone = retrieve(question, k)
        combined = retrieve(previous + " " + question, k)
        selected = merge(combined, alone, k)
        shown = (f"{question}\n(Cette question est peut-être la suite de la précédente : « {previous} ». "
                 f"Si c'est le cas, interprète-la dans ce contexte.)")
    else:
        selected = retrieve(question, k)
        shown = question
    return selected, shown


def ask_with_context(question, previous=None):
    """Like ask(), but a short follow-up is understood with the previous question of the student.
    graph.py runs the same steps as a LangGraph graph."""
    selected, shown = select_chunks(question, previous)
    answer = generate(build_prompt(shown, selected))
    answer, selected = retry_after_refusal(question, answer, selected, previous)
    return answer, cited_sources(answer, selected)
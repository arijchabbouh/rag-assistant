"""Retrieval metrics on eval_questions.json (hit@k and MRR), per question type and per search mode.

usage:
  python evaluate.py                        metrics with the default search mode (SEARCH_MODE)
  python evaluate.py --mode hybrid          metrics with one mode
  python evaluate.py --compare              every mode side by side + the questions whose rank changed
  python evaluate.py --compare --markdown   the same comparison as Markdown tables (README, results.md)
  python evaluate.py "what changed"         also add one line per evaluated mode to results.md
"""
import json
import sys
import time
from datetime import date
from pathlib import Path

from build_prompt import (retrieve, chunks, TOP_K, TOP_K_ENUM, is_enumeration, SEARCH_MODE, SEARCH_MODES)

KS = (1, 3, 5, TOP_K)
DETAIL_K = 25    # ranks are read up to 25 to show how far a miss is; the metrics only count ranks <= TOP_K
RESULTS = Path("results.md")
TYPES = ("direct", "paraphrase", "noisy", "crosslingual")

questions = json.load(open("eval_questions.json", encoding="utf-8"))


def is_correct(chunk, q):
    """Correct = right file AND all the keywords appear in the chunk."""
    if q["source"].lower() not in chunk["source"].lower():
        return False
    text = chunk["text"].lower()
    return all(k.lower() in text for k in q["keywords"])


def metrics(ranks):
    """ranks = position of the first correct chunk for each question (None = not in the top TOP_K)."""
    n = len(ranks)
    hits = {k: sum(1 for r in ranks if r and r <= k) / n for k in KS}
    # MRR: 1 point if the right chunk is first, 1/2 if second, 1/3 if third... 0 if absent
    mrr = sum(1 / r for r in ranks if r) / n
    return hits, mrr


def evaluate(mode, verbose=False):
    """Search every question with one mode. Returns per-question ranks (up to DETAIL_K), ranks per type
    (None beyond TOP_K, as the LLM only sees TOP_K chunks) and the mean search time per question."""
    retrieve("préchauffage", 1, mode=mode)          # first call loads things lazily: not timed
    detail, by_type, seconds, archive_questions = {}, {}, [], 0
    for q in questions:
        # safety net: if no chunk can ever match, the keywords are wrong
        if not any(is_correct(c, q) for c in chunks):
            print(f"BAD KEYWORDS  {q['question']}  (no chunk matches source + keywords)")
            continue
        # a question whose answer is in an archived document is asked "as if the student wanted the archive";
        # otherwise it could never be found (archived chunks are left out by default)
        in_archive = all(c.get("status") == "archive" for c in chunks if is_correct(c, q))
        archive_questions += in_archive
        start = time.perf_counter()
        top = retrieve(q["question"], DETAIL_K, include_archive=True if in_archive else None, mode=mode)
        seconds.append(time.perf_counter() - start)
        rank = next((pos for pos, c in enumerate(top, start=1) if is_correct(c, q)), None)
        detail[q["question"]] = rank
        by_type.setdefault(q.get("type", "direct"), []).append(rank if rank and rank <= TOP_K else None)
        if verbose:
            if rank and rank <= TOP_K:
                print(f"OK    (rank {rank})  {q['question']}")
            else:
                print(f"MISS  ({'rank ' + str(rank) if rank else 'not in top ' + str(DETAIL_K)})  {q['question']}")
                print(f"                top result was: {top[0]['source']} (page {top[0]['page']})")
    return {"mode": mode, "detail": detail, "by_type": by_type,
            "all": [r for t in by_type.values() for r in t],
            "time": sum(seconds) / len(seconds), "archive_questions": archive_questions}


def print_table(results):
    print(f"\n{'type':<14}{'mode':<16}{'n':>4}" + "".join(f"{'hit@' + str(k):>8}" for k in KS)
          + f"{'MRR':>8}{'time':>9}")
    for name in [t for t in TYPES if t in results[0]["by_type"]] + ["ALL"]:
        for res in results:
            ranks = res["all"] if name == "ALL" else res["by_type"][name]
            hits, mrr = metrics(ranks)
            time_cell = f"{res['time'] * 1000:>7.0f}ms" if name == "ALL" else ""
            print(f"{name:<14}{res['mode']:<16}{len(ranks):>4}" + "".join(f"{100 * hits[k]:>7.0f}%" for k in KS)
                  + f"{mrr:>8.3f}" + time_cell)


def markdown_tables(results):
    rows = ["| Mode | hit@1 | hit@3 | hit@5 | hit@8 | MRR | mean search time |", "|---|---|---|---|---|---|---|"]
    for res in results:
        hits, mrr = metrics(res["all"])
        rows.append(f"| {res['mode']} | " + " | ".join(f"{100 * hits[k]:.0f}%" for k in KS)
                    + f" | {mrr:.3f} | {res['time'] * 1000:.0f} ms |")
    rows += ["", "| Type | Mode | n | hit@1 | hit@3 | hit@5 | hit@8 | MRR |", "|---|---|---|---|---|---|---|---|"]
    for name in [t for t in TYPES if t in results[0]["by_type"]]:
        for res in results:
            hits, mrr = metrics(res["by_type"][name])
            rows.append(f"| {name} | {res['mode']} | {len(res['by_type'][name])} | "
                        + " | ".join(f"{100 * hits[k]:.0f}%" for k in KS) + f" | {mrr:.3f} |")
    return "\n".join(rows)


def changed_questions(before, after):
    """Questions whose rank moved between two modes: (question, type, old rank, new rank), best gains first."""
    def value(r):          # a miss beyond DETAIL_K counts as rank DETAIL_K + 1
        return r if r else DETAIL_K + 1
    types = {q["question"]: q.get("type", "direct") for q in questions}
    moved = [(q, types[q], before["detail"][q], after["detail"][q]) for q in before["detail"]
             if before["detail"][q] != after["detail"][q]]
    return sorted(moved, key=lambda m: value(m[3]) - value(m[2]))


def show_rank(r):
    return str(r) if r else f">{DETAIL_K}"


def main(argv):
    modes, label, compare, markdown = [], [], False, False
    args = iter(argv)
    for a in args:
        if a == "--mode":
            modes.append(next(args))
        elif a == "--compare":
            compare = True
        elif a == "--markdown":
            markdown = True
        else:
            label.append(a)
    if compare:
        modes = list(SEARCH_MODES)
    modes = modes or [SEARCH_MODE]
    for m in modes:
        if m not in SEARCH_MODES:
            raise SystemExit(f"unknown mode {m!r}: use one of {', '.join(SEARCH_MODES)}")

    results = [evaluate(m, verbose=len(modes) == 1) for m in modes]

    enum = [q["question"] for q in questions if is_enumeration(q["question"])]
    print(f"\n{len(enum)}/{len(questions)} questions detected as enumeration (they get {TOP_K_ENUM} chunks "
          f"instead of {TOP_K}; ranks are still measured in the top {TOP_K})")
    print(f"{results[0]['archive_questions']}/{len(questions)} questions have their answer in an archived document "
          f"(searched with archives included)")
    print_table(results)

    for before, after in zip(results, results[1:]):
        moved = changed_questions(before, after)
        print(f"\nRank changes {before['mode']} -> {after['mode']} ({len(moved)} questions; >{DETAIL_K} = not found):")
        for q, kind, old, new in moved:
            sign = "better" if (new or DETAIL_K + 1) < (old or DETAIL_K + 1) else "worse "
            print(f"  {sign} {show_rank(old):>4} -> {show_rank(new):<4} [{kind}] {q}")

    if markdown:
        print("\n" + markdown_tables(results))

    if label:
        if not RESULTS.exists():
            header = "| Date | Change | Questions | " + " | ".join(f"hit@{k}" for k in KS) + " | MRR |\n"
            RESULTS.write_text(header + "|---" * (4 + len(KS)) + "|\n", encoding="utf-8")
        with open(RESULTS, "a", encoding="utf-8") as f:
            for res in results:
                hits, mrr = metrics(res["all"])
                change = " ".join(label) + (f" [search: {res['mode']}]" if len(results) > 1 or compare else "")
                f.write(f"| {date.today()} | {change} | {len(res['all'])} | "
                        + " | ".join(f"{100 * hits[k]:.0f}%" for k in KS) + f" | {mrr:.3f} |\n")
        print(f"\n{len(results)} line(s) added to {RESULTS}")


if __name__ == "__main__":
    main(sys.argv[1:])

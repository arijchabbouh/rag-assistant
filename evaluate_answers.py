"""Evaluation of the ANSWERS (full pipeline, real Gemini calls) on eval_answers.json.

usage:
  python evaluate_answers.py --mode semantic            answer the 30 questions (cached answers are reused)
  python evaluate_answers.py --mode hybrid+rerank
  python evaluate_answers.py --report semantic hybrid+rerank [--markdown] [--doubtful 10]
                                                         scores from the cached answers only, no API call
options: --pause 6 (seconds after each real call), --refresh (ask again even if cached),
         --only "text" (repeatable: only the questions containing one of the texts)

Every answer is saved in answer_runs/answers_<mode>.json with the excerpts given to Gemini, for reading by hand.
answer_runs/ is not in git: it contains text of the school documents.
Scores (automatic, to be checked by hand):
  facts      all the must_contain facts are in the answer (case, accents, dashes ignored)
  cited      a cited source file contains must_cite
  refusal    the answer is the refusal sentence (ask.is_refusal) exactly when should_refuse is true
"""
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

QUESTIONS = Path("eval_answers.json")
RUNS = Path("answer_runs")
MODES = ("semantic", "hybrid", "hybrid+rerank")


# ------------------------------------------------------------------- scoring (no pipeline needed)

def normalize(text):
    """Lowercase, no accents, typographic apostrophes, dashes as spaces, single spaces, "65 %" -> "65%"."""
    text = unicodedata.normalize("NFD", text.lower().replace("’", "'"))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    text = re.sub(r"[-–—]", " ", text)
    text = re.sub(r"\s*%", "%", text)
    return re.sub(r"\s+", " ", text)


def fact_found(fact, answer):
    """A fact is a string, a "re:" regex, or a list of accepted variants of one of those."""
    norm = normalize(answer)
    for alt in (fact if isinstance(fact, list) else [fact]):
        if alt.startswith("re:"):
            if re.search(alt[3:], norm):
                return True
        elif normalize(alt) in norm:
            return True
    return False


REFUSAL_START = "je ne trouve pas cette information"     # same test as ask.is_refusal, without importing ask


def is_refusal(answer):
    return normalize(answer).strip().lstrip("«\"' ").startswith(REFUSAL_START)


def score(item, record):
    answer = record["answer"]
    refused = is_refusal(answer)
    result = {"refused": refused, "refusal_ok": refused == item["should_refuse"]}
    if item["should_refuse"]:
        result.update(facts_ok=None, missing=[], cited_ok=None, invention=not refused, false_refusal=False)
    else:
        missing = [f for f in item["must_contain"] if not fact_found(f, answer)]
        files = [s["source"] for s in record["sources"]]
        result.update(facts_ok=not missing, missing=missing,
                      cited_ok=any(item["must_cite"].lower() in f.lower() for f in files),
                      invention=False, false_refusal=refused)
    return result


# ------------------------------------------------------------------- running the pipeline

def load_cache(mode):
    path = RUNS / f"answers_{mode.replace('+', '_')}.json"
    return path, (json.loads(path.read_text(encoding="utf-8")) if path.exists() else {})


def excerpts_of(prompt):
    """The numbered excerpts of a prompt built by build_prompt(): [(n, header, text)]."""
    if "EXTRAITS :" not in prompt:
        return []
    body = prompt.split("EXTRAITS :", 1)[1].split("\n\nQUESTION :", 1)[0].strip()
    pattern = re.compile(r"\[(\d+)\] \(([^\n]*?)\)\n(.*?)(?=\n\n\[\d+\] \(|\Z)", re.S)
    return [{"n": int(m.group(1)), "header": m.group(2), "text": m.group(3)} for m in pattern.finditer(body)]


def run(mode, items, pause, refresh, only):
    os.environ["SEARCH_MODE"] = mode            # read by build_prompt when it is imported
    import ask
    import build_prompt
    import followup
    build_prompt.SEARCH_MODE = mode

    calls = {"generate": 0, "requests": 0, "prompts": []}
    real_generate = ask.generate

    def counted_generate(prompt, temperature=None):
        calls["generate"] += 1
        calls["prompts"].append(prompt)
        return real_generate(prompt, temperature)

    ask.generate = followup.generate = counted_generate      # followup imported it by name
    real_request = ask.client.models.generate_content

    def counted_request(*args, **kwargs):
        calls["requests"] += 1
        return real_request(*args, **kwargs)

    ask.client.models.generate_content = counted_request

    RUNS.mkdir(exist_ok=True)
    path, cache = load_cache(mode)
    for n, item in enumerate(items, 1):
        q = item["question"]
        if only and not any(o.lower() in q.lower() for o in only):
            continue
        if q in cache and not refresh:
            print(f"[{n:2}/{len(items)}] cached   {q}")
            continue
        for attempt in range(1, 4):
            calls.update(generate=0, requests=0, prompts=[])
            start = time.perf_counter()
            try:
                answer, sources = followup.ask_with_context(q, None)
            except ask.GeminiUnavailable as e:
                print(f"[{n:2}/{len(items)}] Gemini unavailable (try {attempt}/3): {e.user_message[:70]}... waiting 60 s")
                time.sleep(60)
                continue
            seconds = time.perf_counter() - start
            answer_prompts = [p for p in calls["prompts"] if "EXTRAITS :" in p]
            cache[q] = {
                "question": q, "mode": mode, "answer": answer,
                "sources": [{"source": c["source"], "page": c["page"]} for c in sources],
                "excerpts_given": excerpts_of(answer_prompts[-1]) if answer_prompts else [],
                "gemini_calls": calls["generate"], "gemini_requests": calls["requests"],
                "seconds": round(seconds, 2), "date": datetime.now().isoformat(timespec="seconds"),
            }
            path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[{n:2}/{len(items)}] {seconds:5.1f}s {calls['generate']} call(s)  {q}")
            time.sleep(pause)                       # free tier: stay well below the per-minute limit
            break
        else:
            print(f"[{n:2}/{len(items)}] SKIPPED after 3 tries (not cached, will be retried next run): {q}")


# ------------------------------------------------------------------- report

def report(modes, items, markdown, doubtful_n):
    rows, scored = [], {}
    answerable = [i for i in items if not i["should_refuse"]]
    to_refuse = [i for i in items if i["should_refuse"]]
    for mode in modes:
        _, cache = load_cache(mode)
        done = {i["question"]: score(i, cache[i["question"]]) for i in items if i["question"] in cache}
        scored[mode] = (cache, done)
        a = [done[i["question"]] for i in answerable if i["question"] in done]
        r = [done[i["question"]] for i in to_refuse if i["question"] in done]
        recs = [cache[q] for q in done]
        rows.append({
            "mode": mode, "answered": len(done), "of": len(items),
            "facts": f"{sum(s['facts_ok'] for s in a)}/{len(a)}",
            "cited": f"{sum(s['cited_ok'] for s in a)}/{len(a)}",
            "refusals": f"{sum(s['refused'] for s in r)}/{len(r)}",
            "false_refusals": f"{sum(s['false_refusal'] for s in a)}/{len(a)}",
            "inventions": f"{sum(s['invention'] for s in r)}/{len(r)}",
            "time": f"{sum(x['seconds'] for x in recs) / max(len(recs), 1):.1f} s",
            "calls": f"{sum(x['gemini_calls'] for x in recs) / max(len(recs), 1):.2f}",
            "requests": sum(x["gemini_requests"] for x in recs),
        })
    head = ("| Mode | faits corrects | sources citées | refus corrects | faux refus | invention | temps moyen "
            "| appels Gemini / question | requêtes HTTP |")
    lines = [head, "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['mode']} | {r['facts']} | {r['cited']} | {r['refusals']} | {r['false_refusals']} | "
                     f"{r['inventions']} | {r['time']} | {r['calls']} | {r['requests']} |")
    print("\n".join(lines) if markdown else "\n".join(l.replace("|", " ") for l in lines))
    for r in rows:
        if r["answered"] < r["of"]:
            print(f"WARNING {r['mode']}: only {r['answered']}/{r['of']} questions answered (run it again)")

    # per type, facts
    types = sorted({i["type"] for i in items})
    print("\nPer type (facts correct among answerable, or refusals correct among a_refuser):")
    for t in types:
        group = [i for i in items if i["type"] == t]
        cells = []
        for mode in modes:
            cache, done = scored[mode]
            g = [done[i["question"]] for i in group if i["question"] in done]
            ok = sum(s["refusal_ok"] if t == "a_refuser" else bool(s["facts_ok"]) for s in g)
            cells.append(f"{mode} {ok}/{len(g)}")
        print(f"  {t:<11} " + "   ".join(cells))

    if doubtful_n:
        write_doubtful(modes, items, scored, doubtful_n)


def write_doubtful(modes, items, scored, n):
    """The answers most worth reading by hand: facts missing, refusal mismatch, long answer without citation."""
    flagged, spare = [], []
    for mode in modes:
        cache, done = scored[mode]
        for item in items:
            q = item["question"]
            if q not in done:
                continue
            s, rec = done[q], cache[q]
            reasons, weight = [], 0
            if s["missing"]:
                reasons.append("fait(s) absent(s) : " + " ; ".join(
                    " / ".join(f if isinstance(f, list) else [f]) for f in s["missing"]))
                weight += 3 + len(s["missing"])
            if s["false_refusal"]:
                reasons.append("refus alors qu'une réponse est attendue"); weight += 3
            if s["invention"]:
                reasons.append("répond alors qu'un refus est attendu"); weight += 3
            if s["cited_ok"] is False and not s["refused"]:
                reasons.append(f"source attendue non citée ({item['must_cite']})"); weight += 2
            if len(rec["answer"]) > 300 and not re.search(r"\[\d+\]", rec["answer"]):
                reasons.append("réponse longue sans citation [n]"); weight += 2
            if weight:
                flagged.append((weight, len(rec["answer"]), mode, item, rec, reasons))
            else:
                spare.append((0, len(rec["answer"]), mode, item, rec,
                              ["complément : aucun signal, réponse parmi les plus longues"]))
    flagged.sort(key=lambda f: (-f[0], -f[1]))
    if len(flagged) < n:                       # fewer signals than requested: add the longest other answers
        flagged += sorted(spare, key=lambda f: -f[1])[: n - len(flagged)]
    out = ["# Réponses à relire à la main", "",
           f"Généré le {datetime.now():%Y-%m-%d %H:%M} par evaluate_answers.py ({', '.join(modes)}). "
           "Les raisons sont des signaux automatiques, pas un jugement.", ""]
    for k, (weight, _, mode, item, rec, reasons) in enumerate(flagged[:n], 1):
        out += [f"## {k}. [{mode}] {item['question']}", "",
                f"- Type : {item['type']} ; refus attendu : {item['should_refuse']}",
                f"- Signaux : {' ; '.join(reasons)}",
                f"- Attendu : {item.get('must_contain')} ; source attendue : {item.get('must_cite')}",
                f"- Appels Gemini : {rec['gemini_calls']} ; temps : {rec['seconds']} s", "",
                "**Réponse :**", "", "> " + rec["answer"].strip().replace("\n", "\n> "), "",
                "**Sources citées :** " + (", ".join(s["source"] + " p" + str(s["page"]) for s in rec["sources"])
                                          or "aucune"),
                "", f"**Extraits fournis à Gemini ({len(rec['excerpts_given'])}) :**", ""]
        for e in rec["excerpts_given"]:
            text = re.sub(r"\s+", " ", e["text"])
            out.append(f"- [{e['n']}] ({e['header']}) {text}")
        out.append("")
    path = RUNS / f"doubtful_{'_vs_'.join(m.replace('+', '_') for m in modes)}.md"
    path.write_text("\n".join(out), encoding="utf-8")
    print(f"\n{min(n, len(flagged))} doubtful answers (of {len(flagged)} flagged) written to {path}")
    for weight, _, mode, item, rec, reasons in flagged[:n]:
        print(f"  [{mode}] {item['question'][:70]}  <- {' ; '.join(reasons)[:110]}")


def main(argv):
    items = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    args = list(argv)
    flag = lambda name: name in args and not args.remove(name)     # noqa: E731
    value = lambda name, default: (args.pop(args.index(name) + 1), args.remove(name))[0] if name in args else default  # noqa: E731
    markdown, refresh = flag("--markdown"), flag("--refresh")
    doubtful_n = int(value("--doubtful", "0"))
    only = []
    while "--only" in args:
        only.append(value("--only", None))
    pause = float(value("--pause", "6"))
    if "--report" in args:
        args.remove("--report")
        modes = args or ["semantic"]
        for m in modes:
            if m not in MODES:
                raise SystemExit(f"unknown mode {m!r}")
        report(modes, items, markdown, doubtful_n)
        return
    mode = value("--mode", "semantic")
    if mode not in MODES:
        raise SystemExit(f"unknown mode {mode!r}: use one of {', '.join(MODES)}")
    run(mode, items, pause, refresh, only)
    report([mode], items, markdown, doubtful_n)


if __name__ == "__main__":
    main(sys.argv[1:])
